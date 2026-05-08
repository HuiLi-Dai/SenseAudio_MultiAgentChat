"""sealed parallel rounds — 决策协议的核心基础设施。

总体思路：
  - 现状的"主C 串行 routing"是同质化、社交锚定、投票趋同的根因。
  - 改造为结构化"sealed parallel rounds": 每一阶段所有 agent 并发独立产出,
    彼此看不到当前轮其他人的输出,只能看到上一阶段的"汇总快照"。
  - 每轮输出格式严格约束,防止 LLM 写论文式收敛。

提供 3 种 round runner,对应决策协议的阶段 1-3：
  1. run_proposal_round       —— 抛方案（"假如是你来做,你会怎么做"）
  2. run_cross_analysis_round —— 交叉分析（"看完所有方案,你最支持哪个,其他为什么不行"）
  3. run_silent_vote_round    —— 沉默投票

阶段 4(主C 唱票 + 高阶判断 + @用户)不在这里,在 moderator.py 里。
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, asdict, field
from typing import List, Optional, Tuple, Callable, Dict

from .agent_loader import AgentInstance
from .bridge_discovery import AgentEndpoint
from .discussion_roles import role_prompt_block, get_role
from .llm_bridge import LlmMessage, call_llm_blocking


# ============== 数据结构 ==============


@dataclass
class Proposal:
    """阶段 1: 单个 agent 的独立提案。"""
    agent_id: str
    agent_name: str
    role: Optional[str]
    summary: str         # 方案概要 ≤40 字
    key_choices: str     # 关键选择 ≤40 字
    rationale: str       # 为什么这么做 ≤40 字
    raw_text: str
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ProposalEvaluation:
    """v1.4：对单个 consolidated proposal 的客观优劣评价。"""
    cid: str
    pros: List[str]   # ≤2 条优势,每条 ≤30 字
    cons: List[str]   # ≤2 条劣势,每条 ≤30 字

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CrossAnalysis:
    """阶段 2: 单个 agent 看完所有共识方案后的独立判断（v1.4 改成基于 consolidated proposals）。"""
    agent_id: str
    agent_name: str
    role: Optional[str]
    preferred_cid: str                       # 偏好哪个 cid (e.g. 'C1')
    preferred_label: str                     # 该 cid 的 concept,显示用
    preferred_reason: str                    # 偏好理由 ≤40 字
    evaluations: List[ProposalEvaluation]    # 对每个 cid 的客观优劣
    raw_text: str
    error: Optional[str] = None

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


@dataclass
class Vote:
    """阶段 3: 单个 agent 的独立投票（投 consolidated proposal cid）。"""
    agent_id: str
    agent_name: str
    role: Optional[str]
    voted_for_cid: str        # 投给哪个 consolidated proposal id (e.g. 'C1')
    voted_for_label: str      # 该 cid 的 concept,UI 显示用
    reason: str               # ≤30 字
    changed_from_analysis: bool
    change_basis: str         # 如果改了,为什么改
    raw_text: str
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ConsolidatedProposal:
    """阶段 1.5: 主C 把同源的 raw proposals 合并出来的"共识方案"。

    后续 cross-analysis / vote 都基于这个集合,不基于原始 raw proposals。
    一个 cid 至少包含 1 位提案者;所有原始提案者必须正好被某个 cid 覆盖一次。
    """
    cid: str                                # 'C1', 'C2', ...
    concept: str                            # ≤30 字, 这个方向是什么
    key_choices: str                        # ≤30 字, 关键选择
    rationale: str                          # ≤40 字
    merged_proposer_names: List[str]        # 被合到这里的原始 agent 名
    distinctive_axis: str                   # ≤30 字, 跟其他 cid 的本质差异

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ConsolidationResult:
    consolidated: List[ConsolidatedProposal]
    merge_reasoning: str           # 主C 自述合并思路, ≤80 字
    raw_text: str
    error: Optional[str] = None
    revision: str = 'initial'      # 'initial' (v1) / 'revised' (v2 after review)
    review_decisions: List[dict] = field(default_factory=list)  # v2 才有: 每个异议的处理

    def to_dict(self) -> dict:
        return {
            'consolidated': [c.to_dict() for c in self.consolidated],
            'merge_reasoning': self.merge_reasoning,
            'raw_text': self.raw_text,
            'error': self.error,
            'revision': self.revision,
            'review_decisions': self.review_decisions,
        }


@dataclass
class MergeReview:
    """阶段 2.5: 单个 agent 对主C 合并的审查反馈（自由文本）。"""
    agent_id: str
    agent_name: str
    role: Optional[str]
    accept: bool                  # True 接受合并 / False 有异议
    review_text: str              # 自由文本反馈(若 accept,通常一句确认;若异议,具体说明)
    raw_text: str
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


# ============== 通用并发执行器 ==============


def _run_parallel(
    members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]],
    build_prompt: Callable[[AgentInstance, Optional[str]], List[LlmMessage]],
    parse: Callable[[AgentInstance, Optional[str], str], object],
    on_error: Callable[[AgentInstance, Optional[str], Exception], object],
    timeout_per_agent: int = 30,
    max_workers: int = 8,
) -> list:
    """通用 sealed parallel round 执行器。

    members: List[(agent, endpoint, role_tag)]
    build_prompt: 给每个 agent 构造 LlmMessage 列表
    parse: LLM 原始返回 → 业务对象
    on_error: 单个 agent 异常时的兜底产物
    """
    if not members:
        return []

    def _one(args):
        agent, ep, role_tag = args
        try:
            msgs = build_prompt(agent, role_tag)
            raw = call_llm_blocking(ep, msgs, timeout=timeout_per_agent).strip()
            return parse(agent, role_tag, raw)
        except Exception as e:
            return on_error(agent, role_tag, e)

    out: list = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_one, m) for m in members]
        for fut in as_completed(futures):
            out.append(fut.result())

    # 按入参顺序返回(便于 UI 稳定渲染)
    order = {a.id: i for i, (a, _, _) in enumerate(members)}
    out.sort(key=lambda p: order.get(getattr(p, 'agent_id', ''), 999))
    return out


def _identity_block(agent: AgentInstance) -> str:
    parts = []
    if agent.identity_md:
        parts.append(f'## 你的身份\n{agent.identity_md}')
    if agent.soul_md:
        parts.append(f'## 你的核心\n{agent.soul_md}')
    return '\n\n'.join(parts)


# ============== 阶段 1: 提案 ==============


_PROP_RE_SUMMARY = re.compile(r'方案概要[:：]\s*(.+?)(?=\n|$)')
_PROP_RE_CHOICES = re.compile(r'关键选择[:：]\s*(.+?)(?=\n|$)')
_PROP_RE_RATIONALE = re.compile(r'为什么这么做[:：]\s*(.+?)(?=\n|$)')


def _build_proposal_prompt(question: str):
    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        sys_parts = [_identity_block(agent)]
        # 角色注入(silent_round=True 让 challenger 走特化版,质疑议题本身)
        rb = role_prompt_block(role_tag, silent_round=True)
        if rb:
            sys_parts.append(rb)
        sys_parts.append('''## 你的任务：抛方案（沉默轮独立产出）

假如这件事完全由**你**做主,你会怎么做?基于你自己的判断独立给出方案。
当前是初始独立产出阶段,你看不到其他人的方案,他们也看不到你的。

## 输出格式（严格 3 行,不要任何其他内容,不要 markdown）

方案概要: <一句话,≤40 字,核心方案是什么>
关键选择: <一句话,≤40 字,你在哪个关键点上做了取舍>
为什么这么做: <一句话,≤40 字,你的核心理由>

不要写"分析"、"思考过程"、"备注"、"补充";只要这 3 行。''')
        return [
            LlmMessage(role='system', content='\n\n'.join([p for p in sys_parts if p])),
            LlmMessage(role='user', content=f'议题：{question}'),
        ]
    return builder


def _parse_proposal(agent: AgentInstance, role_tag: Optional[str], raw: str) -> Proposal:
    m1 = _PROP_RE_SUMMARY.search(raw)
    m2 = _PROP_RE_CHOICES.search(raw)
    m3 = _PROP_RE_RATIONALE.search(raw)
    return Proposal(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        summary=(m1.group(1).strip() if m1 else '(未给出)'),
        key_choices=(m2.group(1).strip() if m2 else '(未给出)'),
        rationale=(m3.group(1).strip() if m3 else '(未给出)'),
        raw_text=raw,
    )


def _proposal_error(agent: AgentInstance, role_tag: Optional[str], e: Exception) -> Proposal:
    return Proposal(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        summary='', key_choices='', rationale='', raw_text='',
        error=str(e)[:200],
    )


def run_proposal_round(
    *,
    question: str,
    members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]],
    timeout_per_agent: int = 30,
    max_workers: int = 8,
) -> List[Proposal]:
    return _run_parallel(
        members,
        _build_proposal_prompt(question),
        _parse_proposal,
        _proposal_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
    )


# ============== 阶段 1.5: 合并同源方案 ==============


def _build_consolidate_prompt(question: str, proposals: List[Proposal],
                              moderator_name: str) -> List[LlmMessage]:
    proposals_text = _format_proposals_listing(proposals)
    sys = f'''你是这场群聊的"{moderator_name}"——立意在所有专家之上的判官。

刚才所有专家独立提出了方案。现在你的任务是**识别同源方案并合并**——
否则 cross-analysis 阶段会出现"虚假分歧"(同一个想法被不同专家用不同行话说出来,系统当成多个方案对比,导致投票被假分散)。

# 合并标准（同时满足以下 3 个维度的就算同源,可以合并到一个 cid）

1. **行业/用户群** 相同（针对哪批客户）
2. **商业模式** 相同（订阅 / 一次性 / 广告 / 开源 / etc）
3. **产品形态** 相同（垂直工具 / 通用平台 / 内容 / 服务 / etc）

只要有一个维度本质不同,就保留为独立方案。

# 工作哲学(关键 - 已修订为更保守)

- **宁可保守不合也不要错合**: 错合的代价 > 漏合
  - 错合(把异源算同源) → agent 在审查阶段会异议触发 v2 修订, 浪费一次 LLM
  - 漏合(同源没合) → cross-analysis 会暴露相似性, 影响有限
- **不要追求完美**: 这是初稿, 各 agent 之后会审查合并并提异议, 你会有机会基于反馈修订
- 但**也不要把明显不同的混在一起**: 例如"订阅制 SaaS"和"开源一次性付费"是不同商业模式, 必须独立
- 通常 K (合并后方案数) = 1-4 个, 极少超过 5
- 如果原始 N 个提案确实方向各不相同, 那 K 可以等于 N (不合并)
- 边界判断时 → 倾向不合 (保守安全)

# 议题

{question}

# 全部专家方案

{proposals_text}

# 输出格式（**严格 JSON 单行**,不要 markdown 代码块,不要其他文字）

{{
  "consolidated": [
    {{
      "cid": "C1",
      "concept": "<这个方向的核心,≤30 字>",
      "key_choices": "<合并后的关键选择,≤30 字>",
      "rationale": "<这个方向之所以值得做的核心理由,≤40 字>",
      "merged_proposer_names": ["专家A的名字","专家B的名字"],
      "distinctive_axis": "<跟其他 cid 的本质差异,≤30 字>"
    }}
  ],
  "merge_reasoning": "<你合并的核心思路,≤80 字>"
}}

# 严格约束（违反会被系统拒收）

- 每个 cid 至少包含 1 位 merged_proposer
- 所有 merged_proposer_names 加起来 = **全部成功提案的专家列表**（每位专家名字只能出现在一个 cid 里,不能重复也不能漏）
- distinctive_axis 用对比语言写,让人一眼看出"这个跟别的差在哪"
'''
    return [
        LlmMessage('system', sys),
        LlmMessage('user', '请输出合并结果（单行 JSON）。'),
    ]


def _parse_consolidation(raw: str, valid_proposer_names: List[str]) -> ConsolidationResult:
    """解析主C 输出的 JSON。如果 JSON 格式不对、字段缺失、覆盖关系不对,返回 error。"""
    import json
    # 容错 markdown 包裹
    s = (raw or '').strip()
    s = re.sub(r'^```(?:json)?\s*', '', s)
    s = re.sub(r'\s*```$', '', s).strip()
    try:
        obj = json.loads(s)
    except Exception as e:
        return ConsolidationResult(
            consolidated=[], merge_reasoning='', raw_text=raw,
            error=f'JSON 解析失败: {e}',
        )

    raw_consolidated = obj.get('consolidated') or []
    if not isinstance(raw_consolidated, list) or not raw_consolidated:
        return ConsolidationResult(
            consolidated=[], merge_reasoning='', raw_text=raw,
            error='consolidated 字段为空或不是 list',
        )

    consolidated: List[ConsolidatedProposal] = []
    seen_proposer_names: set = set()
    valid_set = set(valid_proposer_names)

    for i, c in enumerate(raw_consolidated):
        if not isinstance(c, dict):
            continue
        cid = str(c.get('cid', f'C{i+1}')).strip() or f'C{i+1}'
        names_raw = c.get('merged_proposer_names') or []
        names = [str(n).strip() for n in names_raw if isinstance(n, (str,)) and str(n).strip()]
        # 过滤掉不在 valid_set 里的(LLM 偶尔会脑补名字)
        names = [n for n in names if n in valid_set]
        if not names:
            # 没有有效 proposer → 跳过这一项
            continue
        # 去重 vs 已 seen
        unique_here = [n for n in names if n not in seen_proposer_names]
        if not unique_here:
            continue
        seen_proposer_names.update(unique_here)
        consolidated.append(ConsolidatedProposal(
            cid=cid,
            concept=str(c.get('concept', '')).strip()[:60],
            key_choices=str(c.get('key_choices', '')).strip()[:60],
            rationale=str(c.get('rationale', '')).strip()[:80],
            merged_proposer_names=unique_here,
            distinctive_axis=str(c.get('distinctive_axis', '')).strip()[:60],
        ))

    # 漏掉的 proposer 自动各自成 cid（兜底,防 LLM 漏写）
    missing = [n for n in valid_proposer_names if n not in seen_proposer_names]
    for n in missing:
        consolidated.append(ConsolidatedProposal(
            cid=f'C{len(consolidated)+1}',
            concept=f'{n} 的独立方案（未被主C 合并）',
            key_choices='(同其原始方案)',
            rationale='(主C 未给出合并理由,作为独立方案保留)',
            merged_proposer_names=[n],
            distinctive_axis='(系统兜底添加)',
        ))

    if not consolidated:
        return ConsolidationResult(
            consolidated=[], merge_reasoning='', raw_text=raw,
            error='合并后没有有效 consolidated proposals',
        )

    # 重新规范化 cid 序号 → C1, C2, ...
    for idx, c in enumerate(consolidated, 1):
        if c.cid != f'C{idx}':
            object.__setattr__(c, 'cid', f'C{idx}')

    return ConsolidationResult(
        consolidated=consolidated,
        merge_reasoning=str(obj.get('merge_reasoning', '')).strip()[:160],
        raw_text=raw,
    )


def run_consolidate_round(
    *,
    question: str,
    proposals: List[Proposal],
    moderator_endpoint: AgentEndpoint,
    moderator_name: str,
    timeout: int = 60,
) -> ConsolidationResult:
    """主C 单次调用,把同源 raw proposals 合并成 K 个共识方案。

    失败时(JSON 解析败/覆盖关系错)返回 error 非空的 ConsolidationResult,
    调用方应该 fallback 到"不合并"路径(把每个原始 proposal 当独立 cid)。
    """
    # 只把成功的 proposal 名字纳入合并,失败的 agent 后续也跳过 analysis/vote
    valid_proposers = [p.agent_name for p in proposals if not p.error]
    if not valid_proposers:
        return ConsolidationResult(
            consolidated=[], merge_reasoning='', raw_text='',
            error='没有有效的 proposal 可合并',
        )
    msgs = _build_consolidate_prompt(question, proposals, moderator_name)
    try:
        raw = call_llm_blocking(moderator_endpoint, msgs, timeout=timeout).strip()
    except Exception as e:
        return ConsolidationResult(
            consolidated=[], merge_reasoning='', raw_text='',
            error=f'consolidate LLM 调用失败: {e}',
        )
    return _parse_consolidation(raw, valid_proposers)


def consolidation_fallback(proposals: List[Proposal]) -> ConsolidationResult:
    """主C 合并失败时的兜底:每个有效 proposal 各自成一个 cid（即不合并）。

    这样后续 analysis/vote 仍能跑,只是失去了合并红利,体感会跟 v1.3 一样。
    """
    valid = [p for p in proposals if not p.error]
    consolidated: List[ConsolidatedProposal] = []
    for i, p in enumerate(valid, 1):
        consolidated.append(ConsolidatedProposal(
            cid=f'C{i}',
            concept=p.summary,
            key_choices=p.key_choices,
            rationale=p.rationale,
            merged_proposer_names=[p.agent_name],
            distinctive_axis='(未合并,各自独立)',
        ))
    return ConsolidationResult(
        consolidated=consolidated,
        merge_reasoning='主C 合并失败或跳过,系统兜底:每个原始方案各自独立。',
        raw_text='',
    )


# ============== 阶段 2.5: agent 审查主C 的合并 ==============


def _build_review_prompt(question: str, consolidated: List[ConsolidatedProposal]):
    listing = _format_consolidated_listing(consolidated)

    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        own_cid_obj = _which_cid_for_proposer(consolidated, agent.name)
        own_block = ''
        if own_cid_obj is not None:
            others = [n for n in own_cid_obj.merged_proposer_names if n != agent.name]
            if others:
                own_block = (
                    f'\n\n## 你的方案被合到 **{own_cid_obj.cid}** ({own_cid_obj.concept})\n'
                    f'同阵营还有: {"、".join(others)}'
                )
            else:
                own_block = (
                    f'\n\n## 你的方案是独立 cid **{own_cid_obj.cid}** ({own_cid_obj.concept})\n'
                    f'主C 没把你的方案合到任何其他 cid'
                )

        sys_parts = [_identity_block(agent)]
        rb = role_prompt_block(role_tag, silent_round=False)
        if rb:
            sys_parts.append(rb)

        sys_parts.append(f'''## 你的任务: 审查主C 的合并方案

主C 已经把所有原始方案合并成 {len(consolidated)} 个共识方案 (cid)。
现在请你**独立**审查这次合并是否合理,如有异议直接说出来,主C 会基于反馈重新调整。

**这一轮不是 cross-analysis,不是 vote,只判断"合并是否合理"。**

# 主C 的合并方案
{listing}{own_block}

# 你的判断范围

- **接受**: 合并大体合理。即便有些细节不完全一致,只要在客观上是同方向,可以接受。
- **异议**: 你强烈认为合并错了,具体可能是:
  * 你的方案应该独立成新 cid（说明为什么是真正不同方向）
  * 你的方案应该归到另一个 cid 不是当前的（说明哪个、为什么）
  * 看到 C_X 和 C_Y 应该合并（说明为什么是同方向）
  * 其他你认为合理的调整

# 重要原则

- 如果合并大体合理,**接受**。不要为了表达"独特性"提无意义异议——主C 会觉得你在钻牛角尖
- 只在你**确实**认为合并损害了客观判断时提异议
- 异议要具体,基于事实和方向差异,不能只说"我不同意"
- 直接表达,不要 hedging

# 输出格式 (严格,不要 markdown 代码块)

第一行: **接受** 或 **异议**（单独一个词）
后面 1-3 句话:
- 接受 → 一句简短确认（"我同意这次合并"或"虽然 X 略不同但能接受"）
- 异议 → 具体说明你的诉求 + 客观理由
''')
        return [
            LlmMessage(role='system', content='\n\n'.join([p for p in sys_parts if p])),
            LlmMessage(role='user', content=f'议题: {question}'),
        ]
    return builder


def _parse_review(agent: AgentInstance, role_tag: Optional[str], raw: str) -> MergeReview:
    s = (raw or '').strip()
    # 去 markdown 包裹
    s = re.sub(r'^```\s*', '', s)
    s = re.sub(r'\s*```$', '', s).strip()
    # 第一行严格匹配"接受"或"异议"
    parts = s.split('\n', 1)
    first = parts[0].strip()
    rest = parts[1].strip() if len(parts) > 1 else ''
    # 容错:第一行可能含修饰("接受。"/"异议:" 等)
    accept = ('接受' in first[:6] and '异议' not in first[:6])
    review_text = rest if rest else first
    return MergeReview(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        accept=accept,
        review_text=review_text or ('接受' if accept else '(未给出异议内容)'),
        raw_text=raw,
    )


def _review_error(agent: AgentInstance, role_tag: Optional[str], e: Exception) -> MergeReview:
    return MergeReview(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        accept=True,  # 异常时默认接受(避免一个失败的 review 阻塞流水线)
        review_text='(审查 LLM 调用失败,默认接受合并)',
        raw_text='', error=str(e)[:200],
    )


def run_merge_review_round(
    *,
    question: str,
    consolidated: List[ConsolidatedProposal],
    members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]],
    timeout_per_agent: int = 30,
    max_workers: int = 8,
) -> List[MergeReview]:
    return _run_parallel(
        members,
        _build_review_prompt(question, consolidated),
        _parse_review,
        _review_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
    )


# ============== 阶段 2.7: 主C 基于异议重新合并(只在有异议时跑) ==============


def _build_consolidate_v2_prompt(question: str,
                                  v1_consolidated: List[ConsolidatedProposal],
                                  reviews: List[MergeReview],
                                  moderator_name: str) -> List[LlmMessage]:
    v1_listing = _format_consolidated_listing(v1_consolidated)
    review_lines = []
    for r in reviews:
        if r.error:
            continue
        tag = '[接受]' if r.accept else '[异议]'
        review_lines.append(f'**{r.agent_name}** {tag}: {r.review_text}')
    review_text = '\n\n'.join(review_lines) if review_lines else '(无审查反馈)'

    sys = f'''你是这场群聊的"{moderator_name}"——立意在所有专家之上的判官。

刚才你把 N 个原始方案合并成了 {len(v1_consolidated)} 个 cid。
各 agent 已经对你的合并做了独立审查,反馈如下。
现在请基于这些反馈**重新评估**,产出修订后的合并方案。

# 你的初次合并 (v1)

{v1_listing}

# 各 agent 的审查反馈

{review_text}

# 你的任务: 修订合并方案

**逐条**判断每个异议:
- **合理** (指出了真实方向差异,不是钻牛角尖) → **采纳**: 拆分 / 重分 / 再合
- **不合理** (只是细节不同,不构成方向差异;或是为了显独特) → **驳回**: 维持原合并,**必须给出具体驳回理由**

# 工作哲学

- agent 是各自方案的提出者,**最了解自己方案的真实含义**——异议拆分/独立的诉求要严肃对待
- 但你是判官,**不能盲从**——如果 5 个 agent 都说"我要独立",必须辨别哪些是真不同方向、哪些是钻牛角尖
- **拆分异议优先于合并异议**:agent 说"应该独立"通常比"应该再合"更可信(他们更了解自己方案)
- 完全没有合理异议 → consolidated 列表与 v1 一致(但仍要走完这次调用,review_decisions 列出所有"驳回")
- 如果合并很错(比如 5 个 agent 都对 C2 异议),要敢于大改

# 输出格式 (**严格 JSON 单行**, 不要 markdown 代码块)

{{
  "consolidated": [
    {{
      "cid": "C1",
      "concept": "...",
      "key_choices": "...",
      "rationale": "...",
      "merged_proposer_names": ["..."],
      "distinctive_axis": "..."
    }}
  ],
  "merge_reasoning": "<本次修订的核心思路, ≤80 字, 包含'采纳了哪些异议'的概要>",
  "review_decisions": [
    {{
      "agent_name": "...",
      "decision": "采纳" | "驳回" | "采纳但调整",
      "explanation": "<为什么这样处理这条异议, ≤40 字>"
    }}
  ]
}}

# 严格约束

- 每个 cid 至少 1 位 merged_proposer
- 所有 merged_proposer_names 加起来 = 全部成功提案的专家(每位只在一个 cid)
- review_decisions 必须为**每个**提了反馈的 agent 都列一项 (含接受的)
'''
    return [
        LlmMessage('system', sys),
        LlmMessage('user', '请输出修订后的合并 (单行 JSON)。'),
    ]


def _parse_consolidation_v2(raw: str, valid_proposer_names: List[str]) -> ConsolidationResult:
    """v2 解析:跟 v1 一样但额外抽 review_decisions。"""
    import json
    s = (raw or '').strip()
    s = re.sub(r'^```(?:json)?\s*', '', s)
    s = re.sub(r'\s*```$', '', s).strip()
    try:
        obj = json.loads(s)
    except Exception as e:
        return ConsolidationResult(
            consolidated=[], merge_reasoning='', raw_text=raw,
            error=f'v2 JSON 解析失败: {e}', revision='revised',
        )
    # 复用 v1 的 consolidated 解析逻辑
    base = _parse_consolidation(raw, valid_proposer_names)
    if base.error:
        base.revision = 'revised'
        return base
    # 抽 review_decisions
    rd_raw = obj.get('review_decisions') or []
    review_decisions: List[dict] = []
    if isinstance(rd_raw, list):
        for d in rd_raw:
            if not isinstance(d, dict):
                continue
            review_decisions.append({
                'agent_name': str(d.get('agent_name', '')).strip(),
                'decision': str(d.get('decision', '')).strip(),
                'explanation': str(d.get('explanation', '')).strip()[:120],
            })
    base.revision = 'revised'
    base.review_decisions = review_decisions
    return base


def run_consolidate_v2_round(
    *,
    question: str,
    v1_consolidated: List[ConsolidatedProposal],
    reviews: List[MergeReview],
    valid_proposer_names: List[str],
    moderator_endpoint: AgentEndpoint,
    moderator_name: str,
    timeout: int = 60,
) -> ConsolidationResult:
    """主C 单调,基于 v1 + 各 agent 异议输出修订后的合并。"""
    msgs = _build_consolidate_v2_prompt(question, v1_consolidated, reviews, moderator_name)
    try:
        raw = call_llm_blocking(moderator_endpoint, msgs, timeout=timeout).strip()
    except Exception as e:
        return ConsolidationResult(
            consolidated=[], merge_reasoning='', raw_text='',
            error=f'consolidate v2 LLM 调用失败: {e}', revision='revised',
        )
    return _parse_consolidation_v2(raw, valid_proposer_names)


# ============== 阶段 2: 交叉分析 ==============


_ANA_RE_PREFERRED = re.compile(r'偏好[:：]\s*(C\d+)', re.IGNORECASE)
_ANA_RE_PREFERRED_REASON = re.compile(r'偏好理由[:：]\s*(.+?)(?=\n|$)')


def _format_proposals_listing(proposals: List[Proposal]) -> str:
    """把所有 proposals 渲染成给主C 合并阶段用的列表。"""
    lines = []
    for i, p in enumerate(proposals, 1):
        if p.error:
            lines.append(f'{i}. **{p.agent_name}**：[未响应] {p.error}')
            continue
        lines.append(f'{i}. **{p.agent_name}**')
        lines.append(f'   方案概要: {p.summary}')
        lines.append(f'   关键选择: {p.key_choices}')
        lines.append(f'   为什么: {p.rationale}')
    return '\n'.join(lines)


def _format_consolidated_listing(consolidated: List[ConsolidatedProposal]) -> str:
    """把 consolidated 方案渲染给 analysis/vote prompt 用。"""
    lines = []
    for c in consolidated:
        merged = '、'.join(c.merged_proposer_names) or '(无)'
        lines.append(f'**{c.cid}** — {c.concept}')
        lines.append(f'   关键选择: {c.key_choices}')
        lines.append(f'   理由: {c.rationale}')
        lines.append(f'   差异点: {c.distinctive_axis}')
        lines.append(f'   涵盖原始方案: {merged}')
    return '\n'.join(lines)


def _which_cid_for_proposer(consolidated: List[ConsolidatedProposal], proposer_name: str) -> Optional[ConsolidatedProposal]:
    for c in consolidated:
        if proposer_name in c.merged_proposer_names:
            return c
    return None


def _build_analysis_prompt(question: str, consolidated: List[ConsolidatedProposal]):
    listing = _format_consolidated_listing(consolidated)
    cid_set = '/'.join(c.cid for c in consolidated)

    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        # 这个 agent 的原始提案被合到哪个 cid?
        own_cid_obj = _which_cid_for_proposer(consolidated, agent.name)
        if own_cid_obj is not None:
            others_in_same = [n for n in own_cid_obj.merged_proposer_names if n != agent.name]
            if others_in_same:
                own_block = (
                    f'\n\n## 你的原始方案被主C 合并到了 **{own_cid_obj.cid}**（{own_cid_obj.concept}）\n'
                    f'同样被合到 {own_cid_obj.cid} 的还有：{"、".join(others_in_same)}\n'
                    f'→ 这意味着主C 判定你和这些专家本质上提的是**同一个方向**。\n'
                    f'  如果你认同这个合并,你的偏好应该是 {own_cid_obj.cid}（即支持你的合并阵营）。\n'
                    f'  如果你强烈反对合并(觉得自己的方案被错误归类),你需要在偏好里说出来。'
                )
            else:
                own_block = (
                    f'\n\n## 你的原始方案是独立方向 **{own_cid_obj.cid}**（{own_cid_obj.concept}）\n'
                    f'主C 判定你的方向跟其他专家本质不同,没有合并。\n'
                    f'→ 你是这个方向的唯一代言人。如果你坚持这个独立判断,'
                    f'要为它据理力争(包括指出它相对其他 cid 的不可替代性)。'
                )
        else:
            own_block = '\n\n## 你的原始方案没找到（可能 silent round 失败）。请基于现有 consolidated 方案给客观评价。'

        sys_parts = [_identity_block(agent)]
        rb = role_prompt_block(role_tag, silent_round=False)
        if rb:
            sys_parts.append(rb)

        sys_parts.append(f'''## 你的任务: 交叉分析（沉默轮独立产出）

主C 已经把所有原始方案合并成 {len(consolidated)} 个**共识方案**（cid: {cid_set}）。
注意:刚才已经过了一轮"合并审查",合并方案已经吸纳了各 agent 的异议。
现在请你**独立**评估这些共识方案,给出你**真实客观**的判断。

# 全部共识方案

{listing}{own_block}

## 评估要求 — 关键原则: **客观判断,既不锚定也不退让**

你的任务是**真正客观地分析每个 cid 的优劣**,然后**基于事实选最优**——
不管最优的是你自己的方案/阵营,还是别人的。

### 要避开的两种偏见 (都会让讨论失真):

**偏见 1 — 社交锚定**: 不要因为多数派站某 cid 就跟随。基于事实判断,不要随大流。

**偏见 2 — 自我维护**: 不要因为某 cid 是"你被合并到的阵营"就盲目支持。
如果别的 cid 论据更扎实、综合优势更高,你应该投那个 cid——
**这才是真正的客观判断,不是"叛变"**。承认别人的方案更好,是理性,不是软弱。

### 真正的判断逻辑

1. 对**每个 cid** 给出 ≤2 条优势 + ≤2 条劣势,基于事实和约束分析。这一栏要诚实——
   不要为了"维护阵营"就把别人方案写成全劣,也不要把自己阵营写成全优。
2. 选一个 cid 作为偏好。判断标准是**这个 cid 客观最优**,不是"我属于这个阵营"。
3. 如果你被合并的 cid 确实最优 → 支持它(对的就是对的)。
4. 如果别的 cid 客观更优 → 投别的 cid(被说服是理性,不是软弱)。
5. 如果你是独立 cid 但发现别的 cid 论据更扎实 → 改投也是合理的。

## 输出格式 (严格, 不要 markdown 代码块, 不要其他文字)

评价:
{chr(10).join([f'- {c.cid}: 优势1 / 优势2 | 劣势1 / 劣势2' for c in consolidated])}

偏好: <从 {cid_set} 选一个, 只写 cid 标签>
偏好理由: <一句话, ≤40 字, 说明为什么是这个 cid 客观最优>

# 评价行格式说明
每行严格遵循: `- C#: 优势文本1 / 优势文本2 | 劣势文本1 / 劣势文本2`
- "/" 分隔多条优势(或劣势), "|" 分隔优势区和劣势区
- 优势/劣势数量各 1-2 条
- 每条 ≤30 字''')
        return [
            LlmMessage(role='system', content='\n\n'.join([p for p in sys_parts if p])),
            LlmMessage(role='user', content=f'议题：{question}'),
        ]
    return builder


# 评价行: `- C1: 优势A / 优势B | 劣势X / 劣势Y`
_ANA_EVAL_LINE = re.compile(r'^\s*-\s*(C\d+)[:：]\s*(.+?)$', re.MULTILINE)


def _parse_eval_line(content: str) -> Tuple[List[str], List[str]]:
    """解析单条评价行的 '优势... | 劣势...' 部分。"""
    pros: List[str] = []
    cons: List[str] = []
    if '|' in content:
        left, right = content.split('|', 1)
    else:
        # 没有竖线,直接当作 pros
        left, right = content, ''
    for chunk in left.split('/'):
        s = chunk.strip()
        if s:
            pros.append(s[:60])
    for chunk in right.split('/'):
        s = chunk.strip()
        if s:
            cons.append(s[:60])
    return pros[:2], cons[:2]


def _parse_analysis(consolidated: List[ConsolidatedProposal]):
    cid_to_concept = {c.cid: c.concept for c in consolidated}
    valid_cids = set(cid_to_concept.keys())

    def parser(agent: AgentInstance, role_tag: Optional[str], raw: str) -> CrossAnalysis:
        # 偏好
        m1 = _ANA_RE_PREFERRED.search(raw)
        pref_cid = m1.group(1).strip().upper() if m1 else ''
        if pref_cid not in valid_cids:
            # 容错:LLM 写了"C1"但用全角等情况, 或者直接用了 concept 字符串
            pref_cid = next((c for c in valid_cids if c in raw), '')
        pref_label = cid_to_concept.get(pref_cid, '(未给出)')
        # 偏好理由
        m2 = _ANA_RE_PREFERRED_REASON.search(raw)
        pref_reason = m2.group(1).strip() if m2 else '(未给出)'
        # 评价行
        evals: List[ProposalEvaluation] = []
        # 找"评价:"段(避免抓到"偏好理由"行)
        eval_section = raw
        idx = raw.find('评价')
        if idx >= 0:
            eval_section = raw[idx:]
            stop_idx = eval_section.find('偏好')
            if stop_idx > 0:
                eval_section = eval_section[:stop_idx]
        for em in _ANA_EVAL_LINE.finditer(eval_section):
            cid = em.group(1).strip().upper()
            if cid not in valid_cids:
                continue
            content = em.group(2).strip()
            pros, cons = _parse_eval_line(content)
            evals.append(ProposalEvaluation(cid=cid, pros=pros, cons=cons))
        return CrossAnalysis(
            agent_id=agent.id, agent_name=agent.name, role=role_tag,
            preferred_cid=pref_cid or '(未给出)',
            preferred_label=pref_label,
            preferred_reason=pref_reason,
            evaluations=evals,
            raw_text=raw,
        )
    return parser


def _analysis_error(agent: AgentInstance, role_tag: Optional[str], e: Exception) -> CrossAnalysis:
    return CrossAnalysis(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        preferred_cid='', preferred_label='', preferred_reason='', evaluations=[],
        raw_text='', error=str(e)[:200],
    )


def run_cross_analysis_round(
    *,
    question: str,
    consolidated: List[ConsolidatedProposal],
    members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]],
    timeout_per_agent: int = 45,
    max_workers: int = 8,
) -> List[CrossAnalysis]:
    return _run_parallel(
        members,
        _build_analysis_prompt(question, consolidated),
        _parse_analysis(consolidated),
        _analysis_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
    )


# ============== 阶段 3: 沉默投票 ==============


_VOTE_RE_VOTED = re.compile(r'投票[:：]\s*(C\d+)', re.IGNORECASE)
_VOTE_RE_REASON = re.compile(r'理由[:：]\s*(.+?)(?=\n|$)')
_VOTE_RE_CHANGED = re.compile(r'是否改变之前的偏好[:：]\s*(.+?)(?=\n|$)')


def _build_vote_prompt(question: str, consolidated: List[ConsolidatedProposal],
                        analyses: List[CrossAnalysis]):
    listing = _format_consolidated_listing(consolidated)
    cid_set = '/'.join(c.cid for c in consolidated)
    cid_to_concept = {c.cid: c.concept for c in consolidated}
    name_to_analysis = {a.agent_id: a for a in analyses}

    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        # 这个 agent 在 consolidated 里的归属
        own_cid_obj = _which_cid_for_proposer(consolidated, agent.name)
        own_block = ''
        if own_cid_obj is not None:
            own_block = (
                f'\n\n## 你的原始方案归属\n'
                f'你的提案被合并到 **{own_cid_obj.cid}** ({own_cid_obj.concept})\n'
                f'同阵营的还有: {"、".join([n for n in own_cid_obj.merged_proposer_names if n != agent.name]) or "(只有你一人,独立方向)"}\n'
            )
        prev_pref = ''
        own_analysis = name_to_analysis.get(agent.id)
        if own_analysis and not own_analysis.error and own_analysis.preferred_cid in cid_to_concept:
            prev_pref = (
                f'\n\n## 你之前的交叉分析倾向\n'
                f'偏好 cid: {own_analysis.preferred_cid} ({own_analysis.preferred_label})\n'
                f'理由: {own_analysis.preferred_reason}\n'
            )

        sys_parts = [_identity_block(agent)]
        rb = role_prompt_block(role_tag, silent_round=False)
        if rb:
            sys_parts.append(rb)

        sys_parts.append(f'''## 你的任务: 投票（沉默轮独立投票）

# 全部共识方案
{listing}{own_block}{prev_pref}

## 投票原则 — 客观判断,不锚定也不死扛

你的目标是**选出客观上你认为最优**的 cid。

### 要避开的两种偏见

**偏见 1 — 社交锚定**: 不要因为别人怎么投就跟随。但你看不到别人的票,所以这是结构上避开的。

**偏见 2 — 自我维护**: 不要因为某 cid 是"你的阵营"就投它。
- 如果你的阵营 cid 客观最优 → 投它(对的就是对的)
- 如果分析阶段你已经发现别的 cid 更优 → 投那个,**承认别人的方案更好是理性,不是软弱**
- 投票阶段是你最后审视的机会:基于全部已知论据,你**真心认为**最优的是哪个?

### 改变倾向的几种合理情况

1. 重新审视后发现你之前偏好的 cid 有具体硬伤
2. 综合权衡另一个 cid 收益明显更高
3. 在分析阶段你看到了别人对某 cid 列出的优势,确实击中了你之前没考虑的角度

如果客观判断你之前偏好的 cid 仍然最优,**坚持它**——这跟"自我维护"不同,前者是基于事实,后者是基于阵营。

## 输出格式 (严格, 不要 markdown 代码块, 不要其他文字)

投票: <从 {cid_set} 选一个, 只写 cid 标签>
理由: <一句话, ≤30 字, 说明为什么这个 cid 客观最优>
是否改变之前的偏好: 是 / 否 （如果是, 补一句具体改变的依据）''')
        return [
            LlmMessage(role='system', content='\n\n'.join([p for p in sys_parts if p])),
            LlmMessage(role='user', content=f'议题：{question}'),
        ]
    return builder


def _parse_vote_for_cid(consolidated: List[ConsolidatedProposal]):
    cid_to_concept = {c.cid: c.concept for c in consolidated}
    valid_cids = set(cid_to_concept.keys())

    def parser(agent: AgentInstance, role_tag: Optional[str], raw: str) -> Vote:
        m1 = _VOTE_RE_VOTED.search(raw)
        cid = m1.group(1).strip().upper() if m1 else ''
        if cid not in valid_cids:
            # 模糊容错:看 raw 里出现了哪些 cid
            cid = next((c for c in valid_cids if c in raw.upper()), '')
        m2 = _VOTE_RE_REASON.search(raw)
        m3 = _VOTE_RE_CHANGED.search(raw)
        changed_text = (m3.group(1).strip() if m3 else '').strip()
        is_changed = changed_text.startswith('是')
        change_basis = ''
        if is_changed:
            for sep in ['：', ':', ',', '，']:
                if sep in changed_text:
                    change_basis = changed_text.split(sep, 1)[1].strip()
                    break
            if not change_basis and changed_text.startswith('是'):
                change_basis = changed_text[1:].lstrip('，,。 :：').strip() or '(未说明)'
        return Vote(
            agent_id=agent.id, agent_name=agent.name, role=role_tag,
            voted_for_cid=cid or '(未明确)',
            voted_for_label=cid_to_concept.get(cid, '(未明确)'),
            reason=(m2.group(1).strip() if m2 else '(未给出)'),
            changed_from_analysis=is_changed,
            change_basis=change_basis,
            raw_text=raw,
        )
    return parser


def _vote_error(agent: AgentInstance, role_tag: Optional[str], e: Exception) -> Vote:
    return Vote(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        voted_for_cid='', voted_for_label='',
        reason='', changed_from_analysis=False, change_basis='',
        raw_text='', error=str(e)[:200],
    )


def run_silent_vote_round(
    *,
    question: str,
    consolidated: List[ConsolidatedProposal],
    analyses: List[CrossAnalysis],
    members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]],
    timeout_per_agent: int = 30,
    max_workers: int = 8,
) -> List[Vote]:
    return _run_parallel(
        members,
        _build_vote_prompt(question, consolidated, analyses),
        _parse_vote_for_cid(consolidated),
        _vote_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
    )


# ============== 唱票（pure 数据,不调 LLM）==============


def tally_votes(votes: List[Vote], consolidated: List[ConsolidatedProposal]) -> Dict[str, int]:
    """投票计数,key 为 cid 字符串。"""
    out: Dict[str, int] = {c.cid: 0 for c in consolidated}
    for v in votes:
        if v.error:
            continue
        cid = v.voted_for_cid.strip()
        if cid in out:
            out[cid] = out.get(cid, 0) + 1
    return out

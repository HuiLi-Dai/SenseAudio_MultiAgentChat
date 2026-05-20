"""sealed parallel rounds — 决策协议的核心基础设施。

总体思路：
  - 现状的"首席秘书串行 routing"是同质化、社交锚定、投票趋同的根因。
  - 改造为结构化"sealed parallel rounds": 每一阶段所有 agent 并发独立产出,
    彼此看不到当前轮其他人的输出,只能看到上一阶段的"汇总快照"。
  - 每轮输出格式严格约束,防止 LLM 写论文式收敛。

提供 3 种 round runner,对应决策协议的阶段 1-3：
  1. run_proposal_round       —— 抛方案（"假如是你来做,你会怎么做"）
  2. run_cross_analysis_round —— 交叉分析（"看完所有方案,你最支持哪个,其他为什么不行"）
  3. run_silent_vote_round    —— 沉默投票

阶段 4(首席秘书唱票 + 高阶判断 + @用户)不在这里,在 moderator.py 里。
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
    """阶段 1: 单个 agent 的独立提案。

    v2.1.0 Bug[23]: 加 `output` 字段。命名/文案/代码等创意穷举类议题,真正的产物
    塞不进 ≤40 字的 summary。新增可选自由文字字段,LLM 把候选清单/代码段/具体文案
    写到 output 里,summary 仍保持简短概要。
    """
    agent_id: str
    agent_name: str
    role: Optional[str]
    summary: str         # 方案概要 ≤40 字
    key_choices: str     # 关键选择 ≤40 字
    rationale: str       # 为什么这么做 ≤40 字
    raw_text: str
    output: str = ''     # v2.1.0: 具体产物(命名/文案/代码),≤500 字,可空
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ProposalEvaluation:
    """v1.4：对单个 consolidated proposal 的客观优劣评价。

    v1.6.1 放宽:数量不限,每条 ≤80 字。每个 cid 的 pros+cons 总长 ≤500 字。
    用户诉求是"完整呈现观点,但总结要简洁不冗余"。
    """
    cid: str
    pros: List[str]   # 数量不限,每条 ≤80 字
    cons: List[str]   # 数量不限,每条 ≤80 字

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
class DebateUtterance:
    """v1.6.1 互怼辩论阶段的单条发言。

    跟 sealed parallel 阶段不同:debate 是**串行 + 看得到前面所有发言**,
    每条发言要引用别人的话反驳。每条之间后端 sleep 1-2s 模拟真实思考节奏。
    每轮 agent 发言顺序随机(模拟"哪个 agent 先想清楚就先怼")。
    """
    agent_id: str
    agent_name: str
    role: Optional[str]
    round_num: int               # 1, 2, 3
    supports_cid: str            # 这条发言力挺哪个 cid (从 [支持 C#] 末尾标注解析)
    supports_label: str          # cid concept,UI 显示用
    text: str                    # 发言全文(口语化、互怼)
    raw_text: str
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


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
    origin: str = 'silent'    # v2.1.0: 'silent' = 独立沉默投票 / 'stance' = 经辩论后立场表态转的票

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ConsolidatedProposal:
    """阶段 1.5: 首席秘书把同源的 raw proposals 合并出来的"共识方案"。

    后续 cross-analysis / vote 都基于这个集合,不基于原始 raw proposals。
    一个 cid 至少包含 1 位提案者;所有原始提案者必须正好被某个 cid 覆盖一次。
    """
    cid: str                                # 'C1', 'C2', ...
    concept: str                            # ≤30 字, 这个方向是什么
    key_choices: str                        # ≤30 字, 关键选择
    rationale: str                          # ≤40 字
    merged_proposer_names: List[str]        # 被合到这里的原始 agent 名
    distinctive_axis: str                   # ≤30 字, 跟其他 cid 的本质差异
    fallback: bool = False                  # True = 系统兜底补入的未合并方案
    source_summary: str = ''                # fallback 时带入原始方案概要,避免后续"信息不足"
    source_key_choices: str = ''
    source_rationale: str = ''
    source_output: str = ''

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ConsolidationResult:
    consolidated: List[ConsolidatedProposal]
    merge_reasoning: str           # 首席秘书自述合并思路, ≤80 字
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
    """阶段 2.5: 单个 agent 对首席秘书合并的审查反馈（自由文本）。"""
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
    on_each: Optional[Callable[[object], None]] = None,
    submit_stagger_s: float = 0.0,
) -> list:
    """通用 sealed parallel round 执行器。

    members: List[(agent, endpoint, role_tag)]
    build_prompt: 给每个 agent 构造 LlmMessage 列表
    parse: LLM 原始返回 → 业务对象
    on_error: 单个 agent 异常时的兜底产物
    on_each: (可选) 每个 agent 完成时立刻触发 — 用于"完成一个 emit 一个"的流式 UI。
    submit_stagger_s: 错峰 submit 的间隔秒数。
        - 0(默认):一次性 submit 全部,真并发
        - >0:每两次 submit 之间 sleep N 秒,让上游网关错峰承压
          解决"一瞬间 N 并发调用直接打爆网关导致大量失败"问题。
          实际并发数仍受 max_workers 限制,所以 submit_stagger_s 主要影响
          调用的"启动时序",不影响吞吐上限。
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

    # v2.1.1 Bug #4: future.result 强制 timeout,防 ThreadPool worker 卡死
    # 单个 LLM 调用最坏 = timeout_per_agent(socket) + rate_limit_backoffs(2+5+10+20=37s) + retry buffer
    # 给 3x timeout_per_agent 作为外层兜底,确保 ThreadPool 整体不会无限卡
    future_timeout = timeout_per_agent * 3 + 30

    out: list = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = []
        future_to_member = {}
        for idx, m in enumerate(members):
            if idx > 0 and submit_stagger_s > 0:
                _time.sleep(submit_stagger_s)
            f = pool.submit(_one, m)
            futures.append(f)
            future_to_member[f] = m
        for fut in as_completed(futures, timeout=future_timeout * 1.5):
            try:
                res = fut.result(timeout=future_timeout)
            except Exception as exc:
                # future.result() 超时或 _one 抛错 → 构造 error 结果(防 daemon 主线程卡死)
                m = future_to_member.get(fut)
                if m:
                    a, _ep, role_tag = m
                    res = on_error(a, role_tag, exc if not isinstance(exc, type) else Exception(str(exc)))
                else:
                    continue
            out.append(res)
            if on_each is not None:
                try:
                    on_each(res)
                except Exception:
                    pass

    # 按入参顺序返回(便于后续 panel/aggregation 的稳定顺序)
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


# 通用字段抓取:容忍 markdown 加粗(**字段**)、编号前缀(1. / 一、)、中英文冒号。
# 多行内容兼容:抓到字段后吃到下一个**任意已知字段名**出现为止(或文末)。
_FIELD_HEAD = r'(?:^|\n)\s*(?:[\-*]\s*|\d+\.\s*|[一二三四五六七八九十]+[、.]\s*)?(?:\*\*|__)?'
_FIELD_TAIL = r'(?:\*\*|__)?\s*[:：]\s*'

# 全字段 label 集合 — 用于 stop lookahead,任一个出现都中止上一字段的吞噬
_ALL_PROP_LABELS = ['方案概要', '关键选择', '关键决策', '关键取舍',
                    '为什么这么做', '为什么', '核心理由', '理由',
                    '具体产物', '产物清单', '候选清单', '具体内容']
_STOP_ANY = '|'.join(re.escape(l) for l in _ALL_PROP_LABELS)


def _make_field_re(label_alts: List[str]) -> re.Pattern:
    """构造字段正则,容忍 markdown / 编号 / 全角冒号 / 多行。"""
    alt = '|'.join(re.escape(a) for a in label_alts)
    return re.compile(
        _FIELD_HEAD + r'(?:' + alt + r')' + _FIELD_TAIL +
        r'(.*?)(?=' + _FIELD_HEAD + r'(?:' + _STOP_ANY + r')' + _FIELD_TAIL + r'|\Z)',
        re.DOTALL,
    )


_PROP_RE_SUMMARY = _make_field_re(['方案概要'])
_PROP_RE_CHOICES = _make_field_re(['关键选择', '关键决策', '关键取舍'])
_PROP_RE_RATIONALE = _make_field_re(['为什么这么做', '为什么', '核心理由', '理由'])
# v2.1.0 Bug[23]: 命名/文案/代码等创意议题的"具体产物"字段,可多行,≤500 字
_PROP_RE_OUTPUT = _make_field_re(['具体产物', '产物清单', '候选清单', '具体内容'])


def _strip_md(s: str) -> str:
    """剥离常见 markdown 标记(**bold**, _italic_, 末尾标点等)。"""
    s = s.strip().rstrip(',，;；').strip()
    s = re.sub(r'\*\*(.+?)\*\*', r'\1', s)
    s = re.sub(r'__(.+?)__', r'\1', s)
    return s.strip()


def _truncate_for_summary(raw: str, limit: int = 80) -> str:
    """parser 全 miss 时的兜底:取 raw 第一段,清掉空行,截到 limit 字。"""
    text = raw.strip()
    if not text:
        return '(空响应)'
    # 取第一段非空内容(整段 raw 第一行 / 第一句)
    first = next((line.strip() for line in text.splitlines() if line.strip()), text)
    first = _strip_md(first)
    if len(first) > limit:
        first = first[:limit] + '...'
    return first


_CREATIVE_TOPIC_KEYWORDS = (
    # 命名类
    '起名', '命名', '取名', '想名字', '想个名', '想下名', '想几个名', '几个名',
    '名字', '中英文名', '英文名', '中文名',
    # 文案类
    '文案', '标语', 'slogan', '口号', '宣传语', '写一段', '写一篇', '写几段',
    # 代码/具体产出
    '写一段代码', '写代码', '代码示例',
    # 候选/穷举
    '列出', '列举', '穷举', '罗列', '候选', '清单', '方案清单',
    # 数量诉求
    '几条', '几组', '几款', '几种', '多个', '多组', '多款', '多条', '多出点', '多出几个',
    # 给/推荐
    '给我几个', '给几个', '多给点', '多想几个', '建议几个', '推荐几个', '想下', '想几个',
)


def _detect_creative_topic(question: str) -> bool:
    """议题是否属于'创意穷举类'(命名/文案/代码/候选清单)。
    用关键词扫描;比 LLM classify 简单可靠。漏判时 LLM 仍可自行判断填 output。"""
    if not question:
        return False
    q = question
    for k in _CREATIVE_TOPIC_KEYWORDS:
        if k in q:
            return True
    return False


def _build_proposal_prompt(question: str):
    is_creative = _detect_creative_topic(question)
    creative_directive = ''
    if is_creative:
        creative_directive = '''

## ⚠ 议题类型识别:创意穷举类(系统已检测)

本议题要你**列出具体产物**(名字/文案/代码/候选清单),不是给方向性建议。
所以"具体产物"字段是**硬性必填**,留空等同未完成方案。

具体要求:
- 直接列出 5+ 个具体候选(名字/文案/代码段),不要只写"我会提供 5 组"
- 用户若要求"中英文对应/特定数量/特定格式",严格按格式列出
- "方案概要"用一句话概括你的整体起名思路/选词策略,产物清单写在"具体产物"段
- 即便你觉得 5 个不够,也起码先给 5 个;宁可多不要少
'''

    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        sys_parts = [_identity_block(agent)]
        # 角色注入(silent_round=True 让 challenger 走特化版,质疑议题本身)
        rb = role_prompt_block(role_tag, silent_round=True)
        if rb:
            sys_parts.append(rb)
        sys_parts.append('''## 你的任务：抛方案（沉默轮独立产出）

假如这件事完全由**你**做主,你会怎么做?基于你自己的判断独立给出方案。
当前是初始独立产出阶段,你看不到其他人的方案,他们也看不到你的。

## 输出格式（核心 3 行 + 1 段产物,不要其他内容,不要 markdown）

方案概要: <一句话,≤40 字,核心方案是什么>
关键选择: <一句话,≤40 字,你在哪个关键点上做了取舍>
为什么这么做: <一句话,≤40 字,你的核心理由>

具体产物: <如果议题需要产出具体内容(命名/文案/代码/列表/几个候选),
完整列在这里,不要抽象总结。≤500 字。例:5 个候选名字 + 每个的设计逻辑;
或 3 段开屏文案;或一段代码。如果议题是纯方向决策类(选 X 还是 Y 路线),
这一字段才可以留空。>

不要写"分析"、"思考过程"、"备注"、"补充";只要上述字段。''' + creative_directive)
        return [
            LlmMessage(role='system', content='\n\n'.join([p for p in sys_parts if p])),
            LlmMessage(role='user', content=f'议题：{question}'),
        ]
    return builder


def _parse_proposal(agent: AgentInstance, role_tag: Optional[str], raw: str) -> Proposal:
    m1 = _PROP_RE_SUMMARY.search(raw)
    m2 = _PROP_RE_CHOICES.search(raw)
    m3 = _PROP_RE_RATIONALE.search(raw)
    m4 = _PROP_RE_OUTPUT.search(raw)
    summary = _strip_md(m1.group(1)) if m1 else ''
    choices = _strip_md(m2.group(1)) if m2 else ''
    rationale = _strip_md(m3.group(1)) if m3 else ''
    output = ''
    if m4:
        # output 允许多行,只 strip 头尾空白,内部保留换行;封顶 500 字防爆容器
        raw_out = m4.group(1).strip().rstrip(',，;；').strip()
        # 去 markdown 加粗包裹但保留换行
        raw_out = re.sub(r'\*\*(.+?)\*\*', r'\1', raw_out, flags=re.DOTALL)
        raw_out = re.sub(r'__(.+?)__', r'\1', raw_out, flags=re.DOTALL)
        if len(raw_out) > 500:
            raw_out = raw_out[:500] + '...'
        output = raw_out
    # 三个核心字段全部 miss → LLM 没按格式输出但 raw_text 可能有内容,
    # 给一个能让用户看到 LLM 实际说了什么的兜底,而不是死板的 "(未给出)"
    if not (summary or choices or rationale) and raw.strip():
        summary = _truncate_for_summary(raw, limit=80)
        choices = '(LLM 未按结构化格式输出,详见折叠原文)'
        rationale = ''
    return Proposal(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        summary=summary or '(未给出)',
        key_choices=choices or '(未给出)',
        rationale=rationale or '(未给出)',
        raw_text=raw,
        output=output,
    )


def _proposal_error(agent: AgentInstance, role_tag: Optional[str], e: Exception) -> Proposal:
    return Proposal(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        summary='', key_choices='', rationale='', raw_text='',
        output='',
        error=str(e)[:200],
    )


def run_proposal_round(
    *,
    question: str,
    members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]],
    timeout_per_agent: int = 30,
    max_workers: int = 8,
    on_each: Optional[Callable[[Proposal], None]] = None,
    submit_stagger_s: float = 0.3,
) -> List[Proposal]:
    return _run_parallel(
        members,
        _build_proposal_prompt(question),
        _parse_proposal,
        _proposal_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
        on_each=on_each,
        submit_stagger_s=submit_stagger_s,
    )


# v2.1.0 P1: 差异化补轮 — 第一轮同质化高时触发,让 agent 看到第一轮所有方案后补一个"被忽略的角度"
def _build_second_propose_prompt(question: str, first_round: List[Proposal]):
    """看完第一轮后,补一个差异化方向。返回的 Proposal 跟第一轮同结构,会跟第一轮一起喂给 consolidate。"""
    valid_first = [p for p in first_round if not p.error and p.summary and p.summary != '(未给出)']
    listing = '\n'.join(
        f'- {p.agent_name}: {p.summary}'
        for p in valid_first
    )

    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        sys_parts = [_identity_block(agent)]
        rb = role_prompt_block(role_tag, silent_round=True)
        if rb:
            sys_parts.append(rb)
        sys_parts.append(f'''## 第二轮:差异化补轮(系统检测到第一轮同质化高)

# 第一轮全部方案速览
{listing}

# 你的任务
观察上面所有方案 — 它们大多数集中在 **同一个方向**。
为了让用户看到完整的方案光谱,你这一轮要补一个 **被普遍忽略的视角或方向**。

## 硬要求
1. 不能跟上面任何一份方案在 **商业模式 / 产品形态 / 技术路径** 上重复
2. 不能硬凑边缘方向 — 差异化必须有真正的 **商业 或 技术合理性**
3. 如果你确实想不到差异化角度,可以放弃这一轮:**直接在方案概要写**:
   `跳过差异化补轮` (不要写别的)
   后续合并阶段会忽略你这条
4. 不要回应第一轮某 agent 的具体内容,你不是来反驳谁的

## 思路提示(参考,可不用)
- 商业模式上:订阅 vs 买断 vs 服务费 vs 抽佣 vs 免费+广告...
- 产品形态上:SaaS vs 软件 vs 硬件 vs API vs 内容 vs 社区...
- 用户群:散户 vs 机构 vs 开发者 vs 学生 vs 海外...
- 切入点:工具 vs 教育 vs 内容 vs 数据 vs 撮合...

## 输出格式(同第一轮,不要 markdown)

方案概要: <一句话,≤40 字>
关键选择: <一句话,≤40 字>
为什么这么做: <一句话,≤40 字,说明为什么这个方向被前面方案忽略>

具体产物: <可选,同第一轮格式>

# 议题(复述,用于聚焦)
{question}''')
        return [
            LlmMessage(role='system', content='\n\n'.join([p for p in sys_parts if p])),
            LlmMessage(role='user', content=f'议题: {question}\n请给一个跟第一轮所有方向都不同的差异化方案。'),
        ]
    return builder


def run_second_propose_round(
    *,
    question: str,
    first_round: List[Proposal],
    members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]],
    timeout_per_agent: int = 30,
    max_workers: int = 8,
    on_each: Optional[Callable[[Proposal], None]] = None,
    submit_stagger_s: float = 0.5,
) -> List[Proposal]:
    """跑差异化补轮。结果跟第一轮 append 后一起喂 consolidate。
    skip 的 agent(summary='跳过差异化补轮')会被外部过滤掉。
    """
    second = _run_parallel(
        members,
        _build_second_propose_prompt(question, first_round),
        _parse_proposal,
        _proposal_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
        on_each=on_each,
        submit_stagger_s=submit_stagger_s,
    )
    # 标记一下: agent_name 加 (差异化补轮) 标签,后续 consolidate 看得到 round 区分
    for p in second:
        if not p.error:
            p.agent_name = f'{p.agent_name} (差异化补轮)'
    return second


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


def _parse_consolidation(
    raw: str,
    valid_proposer_names: List[str],
    proposal_lookup: Optional[Dict[str, Proposal]] = None,
) -> ConsolidationResult:
    """解析首席秘书输出的 JSON。如果 JSON 格式不对、字段缺失、覆盖关系不对,返回 error。"""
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

    proposal_lookup = proposal_lookup or {}

    # 漏掉的 proposer 自动各自成 cid（兜底,防 LLM 漏写）。
    # 关键:兜底方案也必须携带原始方案详情,否则 analysis 阶段只能输出"信息不足"。
    missing = [n for n in valid_proposer_names if n not in seen_proposer_names]
    for n in missing:
        p = proposal_lookup.get(n)
        summary = (p.summary if p else '').strip()
        key_choices = (p.key_choices if p else '').strip()
        rationale = (p.rationale if p else '').strip()
        output = (p.output if p else '').strip()
        consolidated.append(ConsolidatedProposal(
            cid=f'C{len(consolidated)+1}',
            concept=summary[:60] or f'{n} 的独立方案',
            key_choices=key_choices[:60] or '(原始方案未提供关键选择)',
            rationale=rationale[:80] or '(原始方案未提供理由)',
            merged_proposer_names=[n],
            distinctive_axis='首席秘书漏合并,系统按原始方案保留',
            fallback=True,
            source_summary=summary[:120],
            source_key_choices=key_choices[:120],
            source_rationale=rationale[:160],
            source_output=output[:500],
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
    """首席秘书单次调用,把同源 raw proposals 合并成 K 个共识方案。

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
    proposal_lookup = {p.agent_name: p for p in proposals if not p.error}
    return _parse_consolidation(raw, valid_proposers, proposal_lookup)


def consolidation_fallback(proposals: List[Proposal]) -> ConsolidationResult:
    """首席秘书合并失败时的兜底:每个有效 proposal 各自成一个 cid（即不合并）。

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
            source_summary=p.summary,
            source_key_choices=p.key_choices,
            source_rationale=p.rationale,
            source_output=p.output,
        ))
    return ConsolidationResult(
        consolidated=consolidated,
        merge_reasoning='首席秘书合并失败或跳过,系统兜底:每个原始方案各自独立。',
        raw_text='',
    )


# ============== 阶段 2.5: agent 审查首席秘书的合并 ==============


def _build_review_prompt(question: str, consolidated: List[ConsolidatedProposal],
                          proposals: Optional[List[Proposal]] = None):
    """v1.6.1: 多收 proposals,把每个 agent **自己的原始提案文本**回灌进 prompt。
    没有这块,LLM 会把 listing 里的同阵营 agent 名字 / 自己的名字误当作方案名。
    """
    listing = _format_consolidated_listing(consolidated)
    name_to_prop = {p.agent_name: p for p in (proposals or []) if not p.error}

    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        own_cid_obj = _which_cid_for_proposer(consolidated, agent.name)
        own_prop = name_to_prop.get(agent.name)
        own_block = ''

        # 1) 先回灌"你自己的原始提案"具体文本(关键!不能只给 cid 概念)
        if own_prop is not None:
            own_block += (
                f'\n\n## 你自己刚才提交的原始方案(完整内容,以这个为准,不要被 listing 里的名字误导)\n'
                f'- 方案概要: {own_prop.summary}\n'
                f'- 关键选择: {own_prop.key_choices}\n'
                f'- 为什么这么做: {own_prop.rationale}\n'
            )
            if own_prop.output:
                own_block += f'- 具体产物:\n{own_prop.output}\n'
        else:
            # v2.1.0 R2: 中途加入者没有"自己的方案",给他外部观察者身份
            own_block += (
                f'\n\n## ⚠ 你是中途加入这场讨论的\n'
                f'你没参与最早的抛方案阶段,**没有"自己提出过的方案"**。\n'
                f'你的角色是 **外部观察者**:\n'
                f'- 不要假装你有原始方案,不要捏造"我之前的方案是 xxx"\n'
                f'- 站在你的角色背景 + 议题需求上,客观评价首席秘书的合并是否合理\n'
                f'- 异议要基于"合并逻辑本身"(如:这两个 cid 实际是不同方向,不该合;或这个 cid 内部多份提案差异太大,应该拆开),'
                f'不要基于"我会怎么做"\n'
            )
        # 2) 再说明合并归属
        if own_cid_obj is not None:
            others = [n for n in own_cid_obj.merged_proposer_names if n != agent.name]
            if others:
                own_block += (
                    f'\n## 你的方案被首席秘书合到 **{own_cid_obj.cid}** ({own_cid_obj.concept})\n'
                    f'同阵营还有这些专家(他们提案被合到同一个 cid): {"、".join(others)}\n'
                    f'⚠ 注意: "{"、".join(others)}" 是**同阵营专家的名字**,不是方案名;'
                    f'你审查时要对比的是**你自己上面的方案文本**和 {own_cid_obj.cid} 的方向。'
                )
            else:
                own_block += (
                    f'\n## 你的方案是独立 cid **{own_cid_obj.cid}** ({own_cid_obj.concept})\n'
                    f'首席秘书没把你合到其他人的 cid。'
                )

        sys_parts = [_identity_block(agent)]
        rb = role_prompt_block(role_tag, silent_round=False)
        if rb:
            sys_parts.append(rb)

        sys_parts.append(f'''## 你的任务: 审查首席秘书的合并方案

# ⚠ 元任务约束(必读)

**你现在不是在回答用户的原议题**,你是在审查首席秘书把大家的提案合并成 cid 的工作是否合理。

- ✕ **不要**写"我建议..."、"应该选..."、"优劣对比表"、"实操建议" 这种回答原议题的话
- ✕ **不要**给原议题的"我的看法/分析框架/方法论"
- ✓ 只判断:首席秘书把这些 raw proposals 合并成这 {len(consolidated)} 个 cid,**合并本身**是否合理

如果你写出了"## 优劣对比"、"## 实操建议"、"## 我的方案"这种段落 — 你跑题了,会失格。

# 任务详情

首席秘书已经把所有原始方案合并成 {len(consolidated)} 个共识方案 (cid)。
现在请你**独立**审查这次合并是否合理,如有异议直接说出来,首席秘书会基于反馈重新调整。

**这一轮不是 cross-analysis,不是 vote,只判断"合并是否合理"。**

# 首席秘书的合并方案
{listing}{own_block}

# 你的判断范围

- **接受**: 合并大体合理。即便有些细节不完全一致,只要在客观上是同方向,可以接受。
- **异议**: 你强烈认为合并错了,具体可能是:
  * 你的方案应该独立成新 cid（说明为什么是真正不同方向）
  * 你的方案应该归到另一个 cid 不是当前的（说明哪个、为什么）
  * 看到 C_X 和 C_Y 应该合并（说明为什么是同方向）
  * 其他你认为合理的调整

# 重要原则

- 如果合并大体合理,**接受**。不要为了表达"独特性"提无意义异议——首席秘书会觉得你在钻牛角尖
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
    proposals: Optional[List[Proposal]] = None,
    timeout_per_agent: int = 30,
    max_workers: int = 8,
    on_each: Optional[Callable[['MergeReview'], None]] = None,
    submit_stagger_s: float = 0.3,
) -> List[MergeReview]:
    return _run_parallel(
        members,
        _build_review_prompt(question, consolidated, proposals),
        _parse_review,
        _review_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
        on_each=on_each,
        submit_stagger_s=submit_stagger_s,
    )


# ============== 阶段 2.7: 首席秘书基于异议重新合并(只在有异议时跑) ==============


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


def _parse_consolidation_v2(
    raw: str,
    valid_proposer_names: List[str],
    proposal_lookup: Optional[Dict[str, Proposal]] = None,
) -> ConsolidationResult:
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
    base = _parse_consolidation(raw, valid_proposer_names, proposal_lookup)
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
    proposals: Optional[List[Proposal]] = None,
    timeout: int = 60,
) -> ConsolidationResult:
    """首席秘书单调,基于 v1 + 各 agent 异议输出修订后的合并。"""
    msgs = _build_consolidate_v2_prompt(question, v1_consolidated, reviews, moderator_name)
    try:
        raw = call_llm_blocking(moderator_endpoint, msgs, timeout=timeout).strip()
    except Exception as e:
        return ConsolidationResult(
            consolidated=[], merge_reasoning='', raw_text='',
            error=f'consolidate v2 LLM 调用失败: {e}', revision='revised',
        )
    proposal_lookup = {p.agent_name: p for p in (proposals or []) if not p.error}
    return _parse_consolidation_v2(raw, valid_proposer_names, proposal_lookup)


# ============== 阶段 2: 交叉分析 ==============


_ANA_RE_PREFERRED = re.compile(r'偏好[:：]\s*(C\d+)', re.IGNORECASE)
_ANA_RE_PREFERRED_REASON = re.compile(r'偏好理由[:：]\s*(.+?)(?=\n|$)')


def _format_proposals_listing(proposals: List[Proposal]) -> str:
    """把所有 proposals 渲染成给首席秘书合并阶段用的列表。"""
    lines = []
    for i, p in enumerate(proposals, 1):
        if p.error:
            lines.append(f'{i}. **{p.agent_name}**：[未响应] {p.error}')
            continue
        lines.append(f'{i}. **{p.agent_name}**')
        lines.append(f'   方案概要: {p.summary}')
        lines.append(f'   关键选择: {p.key_choices}')
        lines.append(f'   为什么: {p.rationale}')
        # v2.1.0 Bug[23]: 创意议题的具体产物清单透传给 consolidate/analysis prompt
        if p.output:
            indented = '\n'.join('      ' + ln for ln in p.output.splitlines())
            lines.append(f'   具体产物:\n{indented}')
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


def _build_analysis_prompt(question: str, consolidated: List[ConsolidatedProposal],
                            proposals: Optional[List[Proposal]] = None):
    """v1.6.1: 收 proposals,把 agent 自己原始方案文本回灌进 prompt。"""
    listing = _format_consolidated_listing(consolidated)
    cid_set = '/'.join(c.cid for c in consolidated)
    name_to_prop = {p.agent_name: p for p in (proposals or []) if not p.error}

    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        own_cid_obj = _which_cid_for_proposer(consolidated, agent.name)
        own_prop = name_to_prop.get(agent.name)
        own_block = ''

        # 先把自己的原始提案文本回灌(避免 LLM 把 listing 里的同阵营 agent 名误当方案名)
        if own_prop is not None:
            own_block += (
                f'\n\n## 你自己刚才的原始方案(完整内容)\n'
                f'- 方案概要: {own_prop.summary}\n'
                f'- 关键选择: {own_prop.key_choices}\n'
                f'- 为什么这么做: {own_prop.rationale}\n'
            )
            if own_prop.output:
                own_block += f'- 具体产物:\n{own_prop.output}\n'
        else:
            # v2.1.0 R2: 中途加入者作为外部观察者评估
            own_block += (
                f'\n\n## ⚠ 你是中途加入这场讨论的\n'
                f'你没参与最早的抛方案阶段,**没有"自己提出过的方案"**作为评估锚点。\n'
                f'你的角色是 **外部观察者**:\n'
                f'- 不要假装你有原始方案,不要捏造"我倾向 X 因为我之前提过类似..."\n'
                f'- 站在你的角色背景 + 议题需求上,客观评价每个 cid 的优劣\n'
                f'- 给 preferred_cid 时如果没强烈倾向,也可以选你觉得"最合理但不强推"的那个,'
                f'并在 preferred_reason 里说明"作为后加入者,基于 X 角度倾向 C? "\n'
                f'- 客观评价(pros/cons)正常列,这部分跟有无原始方案无关\n'
            )

        if own_cid_obj is not None:
            others_in_same = [n for n in own_cid_obj.merged_proposer_names if n != agent.name]
            if others_in_same:
                own_block += (
                    f'\n## 首席秘书的归类\n'
                    f'你的方案被合并到 **{own_cid_obj.cid}**（{own_cid_obj.concept}）。\n'
                    f'同样被合到 {own_cid_obj.cid} 的同阵营专家:{"、".join(others_in_same)}\n'
                    f'⚠ 这些是**同阵营专家的名字**,不是方案名;评估优劣时基于上面你自己方案的文本判断。\n'
                    f'→ 如果你认同这个合并,偏好选 {own_cid_obj.cid}。如果反对,在 cross-analysis 里说出来。'
                )
            else:
                own_block += (
                    f'\n## 首席秘书的归类\n'
                    f'你的方案是独立 **{own_cid_obj.cid}**（{own_cid_obj.concept}）—— 首席秘书判定你跟其他专家本质不同。\n'
                    f'→ 你是这个方向的唯一代言人。如果坚持独立判断,要为它据理力争(指出相对其他 cid 的不可替代性)。'
                )
        else:
            own_block += '\n## 首席秘书的归类\n你的原始方案未在 consolidated 里找到(可能 silent round 失败)。基于现有 cid 给客观评价。'

        sys_parts = [_identity_block(agent)]
        rb = role_prompt_block(role_tag, silent_round=False)
        if rb:
            sys_parts.append(rb)

        sys_parts.append(f'''## 你的任务: 交叉分析（沉默轮独立产出）

首席秘书已经把所有原始方案合并成 {len(consolidated)} 个**共识方案**（cid: {cid_set}）。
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

1. 对**每个 cid** 给出完整的优劣分析,基于事实和约束。这一栏要诚实——
   不要为了"维护阵营"就把别人方案写成全劣,也不要把自己阵营写成全优。
2. 选一个 cid 作为偏好。判断标准是**这个 cid 客观最优**,不是"我属于这个阵营"。
3. 如果你被合并的 cid 确实最优 → 支持它(对的就是对的)。
4. 如果别的 cid 客观更优 → 投别的 cid(被说服是理性,不是软弱)。
5. 如果你是独立 cid 但发现别的 cid 论据更扎实 → 改投也是合理的。

## 输出格式 (严格, 不要 markdown 代码块, 不要其他文字)

评价:
{chr(10).join([f'- {c.cid}: 优势A / 优势B / ... | 劣势X / 劣势Y / ...' for c in consolidated])}

偏好: <从 {cid_set} 选一个, 只写 cid 标签>
偏好理由: <一句话, ≤60 字, 说明为什么是这个 cid 客观最优>

# 评价行格式 — 严格遵守这 3 条规则

1. **必须有竖线 `|`** 分隔优势区和劣势区。即使某侧只有一条也必须写 `|`。
2. **`|` 左边只放优势,右边只放劣势**。**不允许在 `|` 左边写"劣势:xxx"**——
   遇到劣势就直接换到 `|` 右边继续写。
3. 多条用 `/` 分隔。每条 ≤80 字,每个 cid 的优劣总长 ≤500 字。
4. **数量不限,简洁优先** — 重复观点合并;不要凑数;不要复读机式重复同一个意思。

# 正例 vs 反例

✓ 对: `- C1: 启动快 / 成本低 / 复购高 | 客单价低 / 易复制 / 护城河弱`
✗ 错(把劣势塞在左边): `- C1: 启动快 / 成本低 / 劣势:客单价低 / 易复制 | (无)`
✗ 错(没竖线): `- C1: 启动快 / 客单价低 / 易复制`
✓ 单侧空也要写: `- C1: 启动快 / 成本低 | (无)`''')
        return [
            LlmMessage(role='system', content='\n\n'.join([p for p in sys_parts if p])),
            LlmMessage(role='user', content=f'议题：{question}'),
        ]
    return builder


# 评价行: `- C1: 优势A / 优势B | 劣势X / 劣势Y`
_ANA_EVAL_LINE = re.compile(r'^\s*-\s*(C\d+)[:：]\s*(.+?)$', re.MULTILINE)


# LLM 经常不按 `|` 分隔,而是把劣势用"劣势:xxx"塞进 pros 列表里。
# 识别这些"切换关键词" — 在 chunk 里出现就把后面全部归到对侧。
_CON_SWITCH_RE = re.compile(r'(?:^|[\s,，。;；])\s*(?:劣势|劣\b|缺点|不足|短板|问题|不利|风险点)\s*[:：\-—]\s*', re.IGNORECASE)
_PRO_SWITCH_RE = re.compile(r'(?:^|[\s,，。;；])\s*(?:优势|优\b|优点|长处|强项|有利|亮点)\s*[:：\-—]\s*', re.IGNORECASE)


def _split_pros_cons_by_switch(text: str, current_side: str) -> Tuple[List[str], List[str]]:
    """在已知"当前是 pros 还是 cons"的前提下,扫描文本里的切换关键词,
    遇到就把后续移到对侧。返回 (pros_chunks, cons_chunks)。
    """
    pros: List[str] = []
    cons: List[str] = []
    side = current_side  # 'pros' or 'cons'
    pos = 0
    while pos < len(text):
        # 找下一个最近的切换点
        m_to_con = _CON_SWITCH_RE.search(text, pos)
        m_to_pro = _PRO_SWITCH_RE.search(text, pos)
        next_m = None
        next_side = None
        if m_to_con and m_to_pro:
            if m_to_con.start() < m_to_pro.start():
                next_m, next_side = m_to_con, 'cons'
            else:
                next_m, next_side = m_to_pro, 'pros'
        elif m_to_con:
            next_m, next_side = m_to_con, 'cons'
        elif m_to_pro:
            next_m, next_side = m_to_pro, 'pros'
        # 当前段
        if next_m is None:
            seg = text[pos:]
            (pros if side == 'pros' else cons).append(seg)
            break
        seg = text[pos:next_m.start()]
        if seg.strip():
            (pros if side == 'pros' else cons).append(seg)
        side = next_side
        pos = next_m.end()
    return pros, cons


def _parse_eval_line(content: str) -> Tuple[List[str], List[str]]:
    """解析单条评价行,稳健提取 pros/cons。

    支持的输入格式:
      ① 优势A / 优势B | 劣势X / 劣势Y          标准
      ② 优A / 优B / 劣势:劣X / 劣Y             LLM 偷懒,用"劣势:"切换
      ③ 优势:A / B | 劣势:X / Y                 双侧都加显式标签
      ④ 全在一侧                                 (兜底)

    每条 ≤80 字,每个 cid 总长 ≤500 字,超出截断。
    """
    HARD_PER_LINE = 80
    HARD_TOTAL = 500
    # 第一刀按 `|` 切分(若有);两边各自再按 / + 切换关键词扫
    if '|' in content:
        left, right = content.split('|', 1)
        # 左半默认是 pros 但里面可能也有"劣势:"切换 → 用 switch 扫描
        l_pros, l_cons = _split_pros_cons_by_switch(left, 'pros')
        r_pros, r_cons = _split_pros_cons_by_switch(right, 'cons')
        pros_segs = l_pros + r_pros
        cons_segs = l_cons + r_cons
    else:
        # 没有 `|` → 整段从 pros 开始扫,识别切换关键词把后续移到 cons
        pros_segs, cons_segs = _split_pros_cons_by_switch(content, 'pros')

    # 把每段按 `/` 切碎成具体条目,strip + 长度限制
    def _flatten(segs: List[str]) -> List[str]:
        out: List[str] = []
        for seg in segs:
            for chunk in seg.split('/'):
                s = _strip_md(chunk)
                # 剥可能残留的"优势/劣势:"前缀
                s = re.sub(r'^(?:优势|优|优点|劣势|劣|缺点|不足)\s*[:：\-—]\s*', '', s).strip()
                if s and s != '(无)' and s != '无':
                    out.append(s[:HARD_PER_LINE])
        return out

    pros = _flatten(pros_segs)
    cons = _flatten(cons_segs)

    # 总长截断:依次累加 pros 然后 cons,超 HARD_TOTAL 就丢后面的
    total = 0
    out_pros: List[str] = []
    for p in pros:
        if total + len(p) > HARD_TOTAL:
            break
        out_pros.append(p); total += len(p)
    out_cons: List[str] = []
    for c in cons:
        if total + len(c) > HARD_TOTAL:
            break
        out_cons.append(c); total += len(c)
    return out_pros, out_cons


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
        # v2.1.0 P4: preferred_cid 空或解析不出 → 该 agent analysis 无效,标 error
        # 下游 vote/debate 阶段才能据此过滤,不让 '(未给出)' 进偏好统计
        if not pref_cid:
            return CrossAnalysis(
                agent_id=agent.id, agent_name=agent.name, role=role_tag,
                preferred_cid='', preferred_label='', preferred_reason=pref_reason,
                evaluations=evals, raw_text=raw,
                error='preferred_cid 未给出/无法解析',
            )
        return CrossAnalysis(
            agent_id=agent.id, agent_name=agent.name, role=role_tag,
            preferred_cid=pref_cid,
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
    proposals: Optional[List[Proposal]] = None,
    timeout_per_agent: int = 45,
    max_workers: int = 8,
    on_each: Optional[Callable[[CrossAnalysis], None]] = None,
    submit_stagger_s: float = 0.3,
) -> List[CrossAnalysis]:
    return _run_parallel(
        members,
        _build_analysis_prompt(question, consolidated, proposals),
        _parse_analysis(consolidated),
        _analysis_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
        on_each=on_each,
        submit_stagger_s=submit_stagger_s,
    )


# ============== 阶段 3.5: 互怼辩论(事件驱动,debate_enabled 时跑) ==============
#
# 设计原则(v1.6.1 重写):
#   - **不分轮、不强制每个 agent 都发言**
#   - 每个 agent 自己判断 SPEAK / PASS(基于当前对话有没有新论点要补充)
#   - "被点名的人"自动插队到询问队列头部(A 怼 B → B 优先回应)
#   - C 看到 A 的论点觉得能加一刀就 SPEAK 加入 A 阵营,反之亦然
#   - 隐式终止:连续 3 个 PASS / 总发言 30 / 总询问 50 任一触发
#   - UI 不再显示"第几轮",体感更像真的群聊
#
# 防复读 / 防瞎编硬约束:
#   - 必须指名反驳前面某 agent 的具体话(不能空喊)
#   - 不能重复自己已经说过的论点(必须新角度)
#   - 不能编公司名 / 数据(只用方案特性说话)

import random as _random
import time as _time

_DEBATE_RE_SUPPORTS = re.compile(r'\[支持\s*(C\d+)\s*\]', re.IGNORECASE)
_DEBATE_RE_FIRST_LINE = re.compile(r'^\s*(SPEAK|PASS)\s*$', re.IGNORECASE | re.MULTILINE)


def _format_analyses_for_debate(analyses: List[CrossAnalysis], cid_to_concept: Dict[str, str]) -> str:
    """把交叉分析结果列出来,让 debate 中的 agent 看清各阵营。"""
    lines = []
    for a in analyses:
        if a.error:
            continue
        lines.append(f'- {a.agent_name}:偏好 {a.preferred_cid} ({cid_to_concept.get(a.preferred_cid, "")}) — {a.preferred_reason}')
    return '\n'.join(lines)


def _format_prior_utterances(utterances: List[DebateUtterance]) -> str:
    if not utterances:
        return '(本轮你是第一个发言的)'
    lines = []
    for u in utterances:
        if u.error:
            continue
        tag = f'[支持 {u.supports_cid}]' if u.supports_cid else ''
        lines.append(f'**{u.agent_name}**(第{u.round_num}轮)：{u.text} {tag}')
    return '\n\n'.join(lines)


def _is_agent_recently_mentioned(agent_name: str, prior_utterances: List[DebateUtterance],
                                   look_back: int = 5) -> Tuple[bool, List[str]]:
    """判断 agent 是否在最近 N 条发言里被 @ 了,返回 (是否, [@ 我的人列表])。"""
    if not agent_name or not prior_utterances:
        return False, []
    pattern = re.compile(rf'@{re.escape(agent_name)}(?:\s|$|[^\w一-鿿])')
    callers: List[str] = []
    seen: set = set()
    recent = [u for u in prior_utterances if not u.error][-look_back:]
    for u in recent:
        if u.agent_name == agent_name:
            continue  # 自己 @ 自己不算
        if pattern.search(u.text):
            if u.agent_name not in seen:
                callers.append(u.agent_name)
                seen.add(u.agent_name)
    return bool(callers), callers


def _mode_overlay(mode: str) -> str:
    """根据讨论模式给出特化补充指令(覆盖/强化上面的通用规则)。"""
    if mode == 'roast':
        return '''---

# ⚠ 互怼模式 — **覆盖上面"和谐/客观"指导**

这不是和谐讨论,这是**辩论赛**。你的目标:

- **狠狠挑刺**:专挑对方方案的硬伤、漏洞、不可持续性,把弱点放到放大镜下
- **挑衅语气**:可以用"哈?"、"醒醒"、"你这站不住脚"、"别拿 X 当 Y"、"你说的根本是..."
- **直到对方无话可说**:连续发言 / 追问 / 找出对方论据自相矛盾的地方
- **让步要有代价**:不准"我同意你一半"这种和稀泥。要么 SPEAK 坚持反击、要么 SPEAK 彻底投降(撤回我之前对 C# 的支持,改投 C#)
- **不准空 PASS**:被怼了就要回应,除非你**真的没词**(那也是一种"输")

**纪律仍在**:
- ✕ 不带脏字、不人身攻击
- ✕ 不能复读(换皮也算)
- ✕ 不能编公司名/数据
- ✓ 论据要硬,空喊扣分

记住:**这是辩论赛,要的就是怼出胜负**。和谐讨论的"中间地带"在这个模式下=失格。'''
    elif mode == 'discuss':
        return '''---

# 💬 研讨模式 — 补充规则

这是**合作型讨论**,目标是找出最好的方案,不是辩输赢。

- **风格和谐**:像跟同事一起脑暴,不要挑衅、不要呛对方
- **允许融合方案**:你可以提出"如果把 C2 的 X 优势 + C3 的 Y 优势组合起来,会是更好的方向" — 首席秘书会在最终决策时考虑你的融合建议
- **鼓励补充**:"我同意 @X 这点,再补充一个角度..."这种发言完全 OK
- **被说服很正常**:对方有理就大方承认调整立场
- **没新东西就 PASS**:不为了存在感发言

格式上仍要 @ 引用对象,不许复读自己说过的话。'''
    return ''


def _build_debate_react_prompt(question: str,
                                consolidated: List[ConsolidatedProposal],
                                analyses: List[CrossAnalysis],
                                prior_utterances: List[DebateUtterance],
                                already_spoke_count: int,
                                mode: str = 'discuss',
                                force_pressure_test: bool = False):
    """每个 agent 看到当前对话状态,自主决定 SPEAK 或 PASS。

    mode:
      'discuss' — 研讨模式:和谐、互补、允许提议合并方案优势
      'roast'   — 互怼模式:激烈挑刺、辩论赛、直到对方服输
    """
    listing = _format_consolidated_listing(consolidated)
    cid_set = '/'.join(c.cid for c in consolidated)
    cid_to_concept = {c.cid: c.concept for c in consolidated}
    analyses_block = _format_analyses_for_debate(analyses, cid_to_concept)
    name_to_analysis = {a.agent_id: a for a in analyses}

    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        own_analysis = name_to_analysis.get(agent.id)
        if own_analysis and not own_analysis.error:
            own_block = (
                f'\n## 你在分析阶段的客观判断\n'
                f'偏好 cid:{own_analysis.preferred_cid} ({cid_to_concept.get(own_analysis.preferred_cid, "")})\n'
                f'理由:{own_analysis.preferred_reason}'
            )
        else:
            own_block = '\n## 你的立场\n(分析阶段未明确,基于议题客观选择)'

        my_prior = [u for u in prior_utterances if u.agent_id == agent.id and not u.error]
        my_prior_block = ''
        spoke_too_much_warning = ''
        if my_prior:
            # 全文塞进去(不再 truncate),让 LLM 真正能比对自己说过什么
            lines = [f'  第{idx+1}次:{u.text}' for idx, u in enumerate(my_prior)]
            my_prior_block = (
                f'\n## 你之前在本场讨论说过的全部内容({len(my_prior)} 条)\n'
                + '\n\n'.join(lines)
                + '\n\n→ **绝对不要复读这些论点**。如果新角度真的没有,就 PASS。'
            )
            # 已经发了 ≥3 条 → 强制提示该让贤
            if len(my_prior) >= 3:
                spoke_too_much_warning = (
                    f'\n\n## ⚠ 你已经发言 {len(my_prior)} 次了\n'
                    f'**这场讨论不是你一个人的舞台**,其他 agent 还没充分发言。\n'
                    f'除非你**这次有完全没说过的新角度**,否则 PASS。'
                    f'多发言 ≠ 立场更对,反而会让讨论失衡。'
                )

        prior_block = _format_prior_utterances(prior_utterances)

        # 列出全部 agent 名字给 LLM 知道可以 @ 谁
        all_names = [n for n in [a.agent_name for a in analyses] if n != agent.name]
        names_block = '、'.join(f'@{n}' for n in all_names) if all_names else '(无其他专家)'

        # 关键:检查最近几条是否 @ 了我 → 强制必须 SPEAK 回应
        was_called, callers = _is_agent_recently_mentioned(agent.name, prior_utterances)
        called_block = ''
        if was_called:
            called_block = (
                f'\n\n## 你刚被 @ 了\n'
                f'**{"、".join(callers)}** 在最近的发言里点名 @ 了你,要有交代。\n'
                f'**先看对方说了什么再决定怎么回**:\n'
                f'  - 对方真击中你之前没考虑的点 → 让步(部分或完全),理由具体\n'
                f'  - 对方没击中要害 → 理性坚持,具体说为什么没动摇你\n'
                f'  - 对方的话你之前反驳过、再反驳只是换皮 → **PASS,不要硬怼**\n\n'
                f'判断标准是**对方论据的实际质量**,不是"我必须回应"或"我必须显客观"。'
                f'装没看见、为反击而反击、为让步而让步,三种都失格。'
            )

        sys_parts = [_identity_block(agent)]
        pressure_block = ''
        if force_pressure_test and mode == 'roast':
            pressure_block = f'''

# 🔴 本轮特殊要求:全员偏好一致,但仍要做红队压力测试

大家在分析阶段偏好一致,这不代表方案没有风险。用户选择的是"互怼"模式,所以你的任务不是重复共识,而是**站在反方/审稿人/事故复盘人的角度挑战这个共识方案**。

- 第一轮不要 PASS:必须 SPEAK,至少指出一个你认为最可能翻车的硬伤、边界条件或反例
- 你可以仍然支持原 cid,但要把"什么情况下它会失败"说清楚
- 如果别人已经挑过一个风险,你要换一个新风险,不要复读
- 末尾仍写 `[支持 C#]`,表示被压力测试后你的当前真实立场
'''
        sys_parts.append(f'''## 你的任务:群聊自由讨论中 — 决定 SPEAK 还是 PASS

# 议题
{question}

# 全部共识方案集
{listing}

# 各专家分析阶段的偏好
{analyses_block}
{own_block}{my_prior_block}{spoke_too_much_warning}{called_block}

# 当前对话现场(按时间顺序,你看到的就是大家说到这里)
{prior_block}

# 你可以 @ 的对象
{names_block}
{pressure_block}

---

# 这是自由讨论,不是辩论赛 — **核心原则:诚实**

目的是**找最优方案**,不是赢、也不是显得客观。

**两种都不可取**:
  - ✕ 嘴硬复读(对方有理还硬撑、用换皮话术兜圈)
  - ✕ 墙头草(对方没真说服你,你为了"显得客观"就让步)

**真正的客观 = 诚实判断**:
  - 对方击中你之前没考虑的点 → **如实让步**(承认/部分承认)
  - 对方的反驳没击中要害,你的核心论据没被动摇 → **理性坚持**(给出具体理由)
  - 自己也没真把对方驳倒、又没真被对方说服 → **承认讨论已经到瓶颈**(PASS,不需要再发言)

让步和坚持都正常,关键是**有具体理由**。无理由的硬撑或无理由的让步都是低质量。

---

# 决策第一步:SPEAK 还是 PASS?

✓ **应该 SPEAK 的几种情况(共同要求:你有具体理由,不是为发而发):**
  1. **被反驳后,你的核心论据真没被动摇** — 用具体事实回应,不是换修辞
  2. **对方某个具体论据真的击中了你的盲区** — 公开承认,基于这个新信息调整立场
  3. **想补充一个完全新的角度** — 之前没人提过
  4. **跨多 cid 给出观点** — 一条发言覆盖几个方案

✕ **应该 PASS 的情况(没被 @ 时):**
  - 你的论点已经说过(换皮表达本质相同 → PASS)
  - 别人说了你想说的话(同阵营复述 → PASS)
  - 对方反驳你没有真正回应,只能换修辞重复 → **PASS**(嘴硬不是回应)
  - 对方的论据也没真说服你,但你也无法再有效反驳 → **PASS**(允许讨论自然冷下来)

**记住:讨论质量 ≠ 发言数量。坚持要有理由,让步也要有理由。两者都没有就 PASS。**

# 决策第二步:如果 SPEAK,怎么说?

## ⚠ @ 引用是硬约束

发言开头必须用 `@xxxx` 标注你回应的对象,精准指向某 agent / 某几个 agent。

## 内容要求

1. **真实口语**:像跟同事讨论一样,平等、有来有回
2. **基于事实**:论据来自方案特性,不编公司名/数据
3. **诚实表态**:让步要因为对方真说中了某个点,坚持要因为对方没动摇你的核心论据 — **理由必须具体**
4. **不复读自己说过的**(见上面"你之前说过的话")
5. 一条发言可以**讨论多个 cid**
6. 100-220 字
7. 末尾单独一行:`[支持 C#]`(当前真实立场,改主意了写新的)

## 风格示例(根据**实际情境**选,不是为了模仿某种语气而选)

**真被说服了**(对方某个具体论据击中你的盲区):
- "@小十 你说的'数据源积累'这点我之前没考虑到,确实站得住,我撤回对 C4 的反驳。改投 C4。"

**部分让步**(承认对方某点对,但核心立场没变):
- "@产品经理 你说 C3 的合规刚需我认同,但客单价低这个问题你没回应,所以我还是倾向 C5。"

**理性坚持**(对方反驳没动摇你,给出具体反驳):
- "@AI工程师 你说 C1 启动快,但客单价低导致成本回收周期更长 — 这是'快启动'反而拖累'快盈利'的悖论。我坚持 C3。"

**指出对方论据不成立**(对方说的事实/逻辑有漏洞):
- "@产品经理 你拿'巨头会跟进'否定 C4,但巨头不做小垂直市场,这个论据其实不成立。"

**新角度型**(没人提过的维度):
- "@大家 大家都在比壁垒,但还有一个维度被忽略:冷启动期的获客难度。从这个角度看 C2 可能更可行..."

# 硬约束

- ✕ 不能写"我认为"、"客观分析"、"综合权衡"这种官话
- ✕ 不能编公司名/数据
- ✕ 不能复读你说过的论点(换皮也算复读)
- ✕ 不能为反对而反对
- ✕ SPEAK 时**不带 @ 视为格式错误**
- ✓ 没新论点就 PASS — 这是客观、不是软弱
- ✓ 公开调整立场 — 这是高质量讨论的体现
- ✓ 末尾 `[支持 C#]` 反映**当前真实立场**(可以跟开始时不同)

{_mode_overlay(mode)}

# 输出格式(严格)

第一行必须是 SPEAK 或 PASS 之一(大写)。

PASS:
```
PASS
```

SPEAK:
```
SPEAK
@xxx <你的发言,120-220 字,口语化,可同时@多个对象>

[支持 C#]
```
''')

        return [
            LlmMessage(role='system', content='\n\n'.join([p for p in sys_parts if p])),
            LlmMessage(role='user', content='你看了上面的对话,要 SPEAK 还是 PASS?'),
        ]
    return builder


def _parse_debate_react(consolidated: List[ConsolidatedProposal]):
    """解析 SPEAK / PASS 响应。返回 (is_speak, utterance_or_none)。"""
    cid_to_concept = {c.cid: c.concept for c in consolidated}

    def parser(agent: AgentInstance, role_tag: Optional[str], raw: str) -> Tuple[bool, Optional[DebateUtterance]]:
        if not raw or not raw.strip():
            return False, None

        # 关键:先剥 markdown 代码块包裹(LLM 经常把整段包在 ``` ... ``` 里)
        # 否则首行变成 ``` 而不是 SPEAK,后续解析全错位 → bug:正文里残留字面 "SPEAK"
        clean = raw.strip()
        clean = re.sub(r'^```\w*\s*', '', clean)
        clean = re.sub(r'\s*```$', '', clean).strip()

        # 取首行判断 SPEAK / PASS
        first_line = clean.split('\n', 1)[0].strip().upper()
        first_line_norm = re.sub(r'[^A-Z]', '', first_line)

        if first_line_norm.startswith('PASS'):
            return False, None
        if not first_line_norm.startswith('SPEAK'):
            # 没有明确标记 → 兜底:有内容就当 SPEAK
            if not clean:
                return False, None

        # SPEAK 路径:剥掉首行的 SPEAK 标记,剩下的是发言体
        rest = clean
        if first_line_norm.startswith('SPEAK'):
            parts = rest.split('\n', 1)
            rest = parts[1] if len(parts) > 1 else ''
        rest = rest.strip()

        # 抽 [支持 C#]
        m = _DEBATE_RE_SUPPORTS.search(rest)
        cid = m.group(1).strip().upper() if m else ''
        if cid and cid not in cid_to_concept:
            cid = ''
        body = _DEBATE_RE_SUPPORTS.sub('', rest).strip()

        if not body:
            # 标了 SPEAK 但内容空 → 视为 PASS
            return False, None

        utt = DebateUtterance(
            agent_id=agent.id, agent_name=agent.name, role=role_tag,
            round_num=0,  # v1.6.1 重设计:不再有"轮"概念,统一 0
            supports_cid=cid,
            supports_label=cid_to_concept.get(cid, ''),
            text=body,
            raw_text=raw,
        )
        return True, utt
    return parser


def _extract_mentioned_agents(text: str, members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]]) -> List[AgentInstance]:
    """从一条发言里提取被 @ 的 agent — 用于"被点名的优先入队"。

    优先匹配 @xxx 模式(精准),fallback 到名字 substring 匹配(兜底)。
    @xxx 中的 xxx 跟某个 agent.name 完全相等时才算匹配,避免误匹配子串。
    """
    if not text:
        return []
    out: List[AgentInstance] = []
    seen: set = set()
    # 1) 优先 @xxx 精准匹配
    at_pattern = re.compile(r'@([\w一-鿿]+)')
    at_names = at_pattern.findall(text)
    name_to_agent = {ag.name: ag for ag, _ep, _r in members if ag.name}
    for name in at_names:
        if name in name_to_agent and name_to_agent[name].id not in seen:
            out.append(name_to_agent[name])
            seen.add(name_to_agent[name].id)
    # 2) 如果一个 @ 都没匹到,fallback 到子串匹配(兜底,LLM 偶尔忘 @)
    if not out:
        for ag, _ep, _r in members:
            if ag.id in seen:
                continue
            if ag.name and ag.name in text:
                out.append(ag)
                seen.add(ag.id)
    return out


def run_debate_dynamic(
    *,
    question: str,
    consolidated: List[ConsolidatedProposal],
    analyses: List[CrossAnalysis],
    members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]],
    prior_utterances: Optional[List[DebateUtterance]] = None,
    mode: str = 'discuss',  # 'discuss'(和谐研讨,允许合并方案) / 'roast'(激烈互怼)
    force_pressure_test: bool = False,
    timeout_per_agent: int = 45,
    inter_message_delay: Tuple[float, float] = (1.0, 2.0),
    max_utterances: int = 20,
    max_queries: int = 50,
    consecutive_pass_limit: int = 3,
    on_each: Optional[Callable[[DebateUtterance], None]] = None,
) -> List[DebateUtterance]:
    """事件驱动的自由讨论:每个 agent 自主决定 SPEAK / PASS。

    设计:
      - 队列模式:每次从队头弹一个 agent 询问"基于当前对话,SPEAK 还是 PASS"
      - 被点名的 agent(@xxx)会被插队到队头优先回应
      - **允许同一 agent 连续被询问**(队尾循环回去),支持"连续发言"
      - PASS 的 agent 也回队尾(允许之后看到新内容再 react)
      - 终止:本次新发言 ≥ max_utterances / 询问 ≥ max_queries / 连续 N 次 PASS

    prior_utterances: 上一轮的历史发言(用户选"继续"时传入,LLM 会看到全部历史)。
    返回值:**只包含本次新发的**utterances(不包含 prior)。
    """
    if not members or not consolidated:
        return []
    if max_utterances <= 0:
        return []

    parser = _parse_debate_react(consolidated)
    new_utterances: List[DebateUtterance] = []
    full_history: List[DebateUtterance] = list(prior_utterances or [])

    # 初始队列:随机洗牌
    queue: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]] = list(members)
    _random.shuffle(queue)

    consecutive_pass = 0
    queries = 0
    delay_min, delay_max = inter_message_delay

    id_to_triple = {ag.id: (ag, ep, rt) for ag, ep, rt in members}

    while queries < max_queries and len(new_utterances) < max_utterances and consecutive_pass < consecutive_pass_limit:
        # 队列空(理论上不会,因为每次询问后都重新入队;但保险起见洗一次)
        if not queue:
            queue = list(members)
            _random.shuffle(queue)

        triple = queue.pop(0)
        agent, ep, role_tag = triple
        queries += 1

        if queries > 1 or new_utterances or full_history:
            _time.sleep(_random.uniform(delay_min, delay_max))

        try:
            builder = _build_debate_react_prompt(
                question, consolidated, analyses, full_history, len(full_history), mode,
                force_pressure_test=force_pressure_test,
            )
            msgs = builder(agent, role_tag)
            raw = call_llm_blocking(ep, msgs, timeout=timeout_per_agent).strip()
            is_speak, utt = parser(agent, role_tag, raw)
        except Exception:
            is_speak, utt = False, None
            consecutive_pass += 1
            queue.append(triple)
            continue

        if is_speak and utt is not None:
            new_utterances.append(utt)
            full_history.append(utt)
            consecutive_pass = 0
            if on_each is not None:
                try:
                    on_each(utt)
                except Exception:
                    pass
            # @xxx 点名 → 把那些 agent 插队到队头
            mentioned = _extract_mentioned_agents(utt.text, members)
            for m in mentioned:
                if m.id == agent.id:
                    continue
                queue = [t for t in queue if t[0].id != m.id]
                if m.id in id_to_triple:
                    queue.insert(0, id_to_triple[m.id])
            # 自己也放回队尾,允许后续看到新内容继续 react / 连续发言
            queue.append(triple)
        else:
            # 被 @ 但还 PASS → 不计入"连续 PASS"(prompt 已经强制要求 SPEAK,
            # PASS 视为模型一时没想好,不应该让它误终止讨论)。
            was_called, _ = _is_agent_recently_mentioned(agent.name, full_history)
            if not was_called:
                consecutive_pass += 1
            queue.append(triple)

    return new_utterances


# ============== 阶段 3.6: 立场表态收尾(讨论结束 → 投票之前) ==============
#
# 目的:讨论自然结束 / 用户选投票后,每个 agent 发一条"@首席秘书总结"明确最终立场。
# 这样讨论收尾不再生硬,用户能看到每个 agent 经过讨论后的真实立场调整。
#
# 跟 debate 不同:
#   - sealed parallel(各自独立总结,不再互看)
#   - 每个 agent 都必须发一条(不是 SPEAK / PASS 选择)
#   - 内容固定 = 最终立场 + 关键依据 + (如有)被谁说服
#   - 简短 80-150 字


def _build_stance_prompt(question: str,
                          consolidated: List[ConsolidatedProposal],
                          analyses: List[CrossAnalysis],
                          debate_utterances: List[DebateUtterance],
                          moderator_name: str):
    listing = _format_consolidated_listing(consolidated)
    cid_set = '/'.join(c.cid for c in consolidated)
    cid_to_concept = {c.cid: c.concept for c in consolidated}
    name_to_analysis = {a.agent_id: a for a in analyses}

    # 全场讨论
    debate_block = _format_prior_utterances(debate_utterances) if debate_utterances else '(本场未发生讨论)'

    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        own_analysis = name_to_analysis.get(agent.id)
        analysis_pref = ''
        if own_analysis and not own_analysis.error and own_analysis.preferred_cid:
            analysis_pref = (
                f'\n## 你在分析阶段的偏好\n'
                f'{own_analysis.preferred_cid} ({cid_to_concept.get(own_analysis.preferred_cid, "")})'
            )

        # agent 自己在 debate 中最后一次表达的 cid
        my_utterances = [u for u in (debate_utterances or [])
                          if u.agent_id == agent.id and not u.error and u.supports_cid]
        last_stance_in_debate = my_utterances[-1].supports_cid if my_utterances else ''
        analysis_cid = own_analysis.preferred_cid if (own_analysis and not own_analysis.error) else ''

        last_stance_block = ''
        if last_stance_in_debate:
            last_stance_block = (
                f'\n## 你在讨论中最后一次表达的支持 cid\n'
                f'{last_stance_in_debate} ({cid_to_concept.get(last_stance_in_debate, "")})'
            )

        # 强约束:根据实际立场是否改变,生成针对性的"必须用的句式"提示
        stance_changed = bool(analysis_cid and last_stance_in_debate and analysis_cid != last_stance_in_debate)
        if stance_changed:
            mandatory_block = (
                f'\n\n## 🔴 你的立场在讨论中**实际改变了**\n'
                f'  分析阶段:{analysis_cid}\n'
                f'  讨论后:{last_stance_in_debate}\n\n'
                f'**这条表态必须显式说出"被谁说服"**。不允许糊弄。模板:\n'
                f'> @{moderator_name} 经过讨论我从 {analysis_cid} 改到 {last_stance_in_debate}。'
                f'@某某 在某条发言里提到的"具体论点"击中了我之前没考虑的点 — ...(给出新论据)。\n\n'
                f'必须包含三要素:**"我从 X 改到 Y"** + **指名说服你的人** + **对方的具体论点**。'
                f'缺一不可。'
            )
        elif analysis_cid and last_stance_in_debate and analysis_cid == last_stance_in_debate:
            mandatory_block = (
                f'\n\n## ✅ 你的立场没改\n'
                f'  分析阶段 = 讨论后 = {analysis_cid}\n\n'
                f'**这条表态必须显式说出"维持立场 + 没被动摇的核心论据"**。模板:\n'
                f'> @{moderator_name} 我维持 {analysis_cid}。讨论中 @某某 提了 [对方某点],但 [你的反驳论据],所以我的核心立场没动摇。[支持 {analysis_cid}]\n\n'
                f'禁止说"综合权衡"、"基于以上"这种没立场的废话。'
            )
        else:
            mandatory_block = ''

        sys_parts = [_identity_block(agent)]
        sys_parts.append(f'''## 你的任务:讨论收尾 — 向首席秘书表态最终立场

经过自由讨论,现在该收尾了。请发一条**简短的总结性发言**,@{moderator_name},把你经过讨论后的**真实最终立场**说清楚。

**重要**:你这条表态末尾的 `[支持 C#]` **就是你的投票**(系统会直接拿来算票),不会再单独问你投谁。所以理由必须清晰,选 cid 必须明确,不要中间犹豫。

# 议题
{question}

# 全部共识方案
{listing}{analysis_pref}{last_stance_block}{mandatory_block}

# 整场讨论
{debate_block}

# 这一条要怎么写

**风格:总结性、平和**,不再开新一轮辩论或挑别人的刺。

**必须包含**:
1. 开头 `@{moderator_name}` (向首席秘书表态)
2. 你**最终支持**哪个 cid(从 {cid_set} 选一个)
3. 简短的核心理由(1-2 句):
   - 如果立场**没变**:说一句你坚持的根本理由(讨论中没被动摇的核心论据)
   - 如果立场**变了**:说"经过讨论我从 C# 改到 C#,因为 @某某 的某个具体论点说服了我"
   - 如果你处于**两难**:可以说"我倾向 C# 但 C# 也有合理性,首席秘书你来权衡"
4. 末尾单独一行 `[支持 C#]`

**禁止**:
- ✕ 不要再开新论战、不要怼别人
- ✕ 不要复读你之前讨论中说过的论点
- ✕ 不要写"综合权衡"、"客观判断"这种官话
- ✕ 不要超过 150 字 — 这是表态,不是论文

# 风格示例(选最贴近你情境的)

**立场没变(理性坚持)**:
- "@{moderator_name} 经过讨论,我维持 C3 的立场。**核心理由:合规属于刚性付费,基于法律后果而非偏好,这是讨论中没被动摇的核心**。其他方案的壁垒都软于此。[支持 C3]"

**立场变了(被说服)**:
- "@{moderator_name} 我从 C5 改到 C4。@资深研发工程师 提到的'结果付费 + 诊断即获客'确实击中了我之前没考虑的点 — C4 的冷启动成本远低于我原以为的。[支持 C4]"

**两难**:
- "@{moderator_name} 讨论让我看清 C2 和 C3 各有不可替代的价值。我倾向 C3 因为合规刚需稳,但 C2 的现金流速度也不能忽视,需要你权衡。[支持 C3]"

# 输出(直接写,不用 SPEAK/PASS 标记,不要 markdown 代码块)
''')

        return [
            LlmMessage(role='system', content='\n\n'.join([p for p in sys_parts if p])),
            LlmMessage(role='user', content='请说出你的最终立场。'),
        ]
    return builder


def _parse_stance(consolidated: List[ConsolidatedProposal]):
    cid_to_concept = {c.cid: c.concept for c in consolidated}

    def parser(agent: AgentInstance, role_tag: Optional[str], raw: str) -> DebateUtterance:
        body = raw.strip()
        body = re.sub(r'^```\s*', '', body)
        body = re.sub(r'\s*```$', '', body).strip()
        m = _DEBATE_RE_SUPPORTS.search(body)
        cid = m.group(1).strip().upper() if m else ''
        if cid and cid not in cid_to_concept:
            cid = ''
        return DebateUtterance(
            agent_id=agent.id, agent_name=agent.name, role=role_tag,
            round_num=0,
            supports_cid=cid,
            supports_label=cid_to_concept.get(cid, ''),
            text=body,
            raw_text=raw,
        )
    return parser


def _stance_error(agent: AgentInstance, role_tag: Optional[str], e: Exception) -> DebateUtterance:
    return DebateUtterance(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        round_num=0, supports_cid='', supports_label='',
        text='', raw_text='', error=str(e)[:200],
    )


def run_stance_announcement_round(
    *,
    question: str,
    consolidated: List[ConsolidatedProposal],
    analyses: List[CrossAnalysis],
    debate_utterances: List[DebateUtterance],
    members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]],
    moderator_name: str,
    timeout_per_agent: int = 30,
    max_workers: int = 8,
    on_each: Optional[Callable[[DebateUtterance], None]] = None,
    submit_stagger_s: float = 0.4,
) -> List[DebateUtterance]:
    """讨论结束 → 每个 agent 并行发一条 @首席秘书的最终立场总结。"""
    return _run_parallel(
        members,
        _build_stance_prompt(question, consolidated, analyses, debate_utterances, moderator_name),
        _parse_stance(consolidated),
        _stance_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
        on_each=on_each,
        submit_stagger_s=submit_stagger_s,
    )


# ============== 阶段 3: 沉默投票 ==============


_VOTE_RE_VOTED = re.compile(r'投票[:：]\s*(C\d+)', re.IGNORECASE)
_VOTE_RE_REASON = re.compile(r'理由[:：]\s*(.+?)(?=\n|$)')
_VOTE_RE_CHANGED = re.compile(r'是否改变之前的偏好[:：]\s*(.+?)(?=\n|$)')


def _build_vote_prompt(question: str, consolidated: List[ConsolidatedProposal],
                        analyses: List[CrossAnalysis],
                        debate_utterances: Optional[List['DebateUtterance']] = None):
    listing = _format_consolidated_listing(consolidated)
    cid_set = '/'.join(c.cid for c in consolidated)
    cid_to_concept = {c.cid: c.concept for c in consolidated}
    name_to_analysis = {a.agent_id: a for a in analyses}

    # 把 debate 全场内容拼成块,投票时每个 agent 都看得到完整辩论
    debate_block = ''
    if debate_utterances:
        lines = []
        for u in debate_utterances:
            if u.error:
                continue
            tag = f'[支持 {u.supports_cid}]' if u.supports_cid else ''
            lines.append(f'- **{u.agent_name}**:{u.text} {tag}')
        if lines:
            debate_block = '\n\n## 自由讨论全场\n' + '\n'.join(lines)

    # 每个 agent 在 debate 里"最后一次表达的支持 cid" → 视为讨论结束时的真实立场
    last_debate_stance: Dict[str, str] = {}
    if debate_utterances:
        for u in debate_utterances:
            if u.error or not u.supports_cid:
                continue
            last_debate_stance[u.agent_id] = u.supports_cid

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

        # 立场一致性强约束:讨论里你最后表态的 cid,投票必须跟那个一致
        last_stance = last_debate_stance.get(agent.id)
        stance_block = ''
        if last_stance and last_stance in cid_to_concept:
            stance_block = (
                f'\n\n## ⚠ 你在讨论里最后表态支持的 cid\n'
                f'**{last_stance}** ({cid_to_concept[last_stance]})\n'
                f'投票时**必须**跟这个一致 — 你刚刚公开表态的立场,投票就要兑现。\n'
                f'如果你想改投别的 cid,意味着你之前讨论里的发言是嘴硬/没诚意,这会撕裂你的判断。\n'
                f'**唯一例外**:看完所有 utterances 后,你确实有新的客观判断 → 投票理由里**明确说明**为什么改。'
            )

        sys_parts = [_identity_block(agent)]
        rb = role_prompt_block(role_tag, silent_round=False)
        if rb:
            sys_parts.append(rb)

        sys_parts.append(f'''## 你的任务: 投票（沉默轮独立投票）

# 全部共识方案
{listing}{own_block}{prev_pref}{stance_block}{debate_block}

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
    debate_utterances: Optional[List[DebateUtterance]] = None,
    timeout_per_agent: int = 30,
    max_workers: int = 8,
    on_each: Optional[Callable[[Vote], None]] = None,
    submit_stagger_s: float = 0.5,  # vote 在 debate 后跑,网关已经热,加大错峰
) -> List[Vote]:
    return _run_parallel(
        members,
        _build_vote_prompt(question, consolidated, analyses, debate_utterances),
        _parse_vote_for_cid(consolidated),
        _vote_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
        on_each=on_each,
        submit_stagger_s=submit_stagger_s,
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

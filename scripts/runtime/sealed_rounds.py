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
class Rejection:
    proposer_name: str
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CrossAnalysis:
    """阶段 2: 单个 agent 看完所有提案后的独立判断。"""
    agent_id: str
    agent_name: str
    role: Optional[str]
    preferred_proposer_name: str   # 偏好哪位提出的方案(按 agent 显示名)
    preferred_reason: str          # 偏好理由 ≤40 字
    rejections: List[Rejection]    # 对其他方案的逐一否决
    raw_text: str
    error: Optional[str] = None

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


@dataclass
class Vote:
    """阶段 3: 单个 agent 的独立投票。"""
    agent_id: str
    agent_name: str
    role: Optional[str]
    voted_for_name: str       # 投给哪位提出的方案
    reason: str               # ≤30 字
    changed_from_analysis: bool
    change_basis: str         # 如果改了,为什么改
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


# ============== 阶段 2: 交叉分析 ==============


_ANA_RE_PREFERRED = re.compile(r'偏好[:：]\s*(.+?)(?=\n|$)')
_ANA_RE_PREFERRED_REASON = re.compile(r'偏好理由[:：]\s*(.+?)(?=\n|$)')
_ANA_RE_REJECTION_LINE = re.compile(r'^\s*-\s*([^：:]+?)[:：]\s*(.+?)$', re.MULTILINE)


def _format_proposals_listing(proposals: List[Proposal]) -> str:
    """把所有 proposals 渲染成给 phase 2/3 prompt 用的列表。"""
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


def _build_analysis_prompt(question: str, proposals: List[Proposal]):
    proposals_text = _format_proposals_listing(proposals)

    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        # 找到这个 agent 自己的提案(用来做 position lock)
        own = next((p for p in proposals if p.agent_id == agent.id), None)
        own_block = ''
        if own and not own.error:
            own_block = (
                f'\n\n## 你自己的方案（沉默轮提出）\n'
                f'方案概要: {own.summary}\n'
                f'关键选择: {own.key_choices}\n'
                f'为什么: {own.rationale}\n'
            )

        sys_parts = [_identity_block(agent)]
        rb = role_prompt_block(role_tag, silent_round=False)
        if rb:
            sys_parts.append(rb)

        sys_parts.append(f'''## 你的任务：交叉分析（沉默轮独立产出）

所有专家的方案现在都摆出来了。**独立**评估,给出你的判断。
当前是独立产出阶段,你看不到其他人怎么评估,他们也看不到你的。

# 全部方案
{proposals_text}{own_block}

## 评估约束 — position lock
- 你之前的初始方案要默认坚持,允许投自己。
- 不要因为"显得专业"就软化倾向 / 不要"求和谐"。
- 改变倾向只在以下条件成立时合理：
  (1) 别人的方案里有具体新论据 / 新约束击中你的盲点
  (2) 你发现自己方案有不可修复的硬伤
  否则即使是少数派也要坚持。

## 输出格式（严格,不要 markdown）

偏好: <你最支持谁的方案？写提出者的名字,可以选自己>
偏好理由: <一句话,≤40 字>
否决:
- <提出者名>: <这个方案不行的具体理由,一句话>
- <提出者名>: <这个方案不行的具体理由,一句话>
（除你支持的之外,**每个**其他方案都要写一行否决理由,不要敷衍）''')
        return [
            LlmMessage(role='system', content='\n\n'.join([p for p in sys_parts if p])),
            LlmMessage(role='user', content=f'议题：{question}'),
        ]
    return builder


def _parse_analysis(proposals: List[Proposal]):
    name_to_id = {p.agent_name: p.agent_id for p in proposals}

    def parser(agent: AgentInstance, role_tag: Optional[str], raw: str) -> CrossAnalysis:
        m1 = _ANA_RE_PREFERRED.search(raw)
        m2 = _ANA_RE_PREFERRED_REASON.search(raw)
        # 只取"否决:"标题后面的部分,避免匹配到"偏好理由"那行
        rejections_section = ''
        idx = raw.find('否决')
        if idx >= 0:
            rejections_section = raw[idx:]
        rejs: List[Rejection] = []
        for rm in _ANA_RE_REJECTION_LINE.finditer(rejections_section):
            name = rm.group(1).strip()
            reason = rm.group(2).strip()
            if name and reason:
                rejs.append(Rejection(proposer_name=name, reason=reason))
        return CrossAnalysis(
            agent_id=agent.id, agent_name=agent.name, role=role_tag,
            preferred_proposer_name=(m1.group(1).strip() if m1 else '(未给出)'),
            preferred_reason=(m2.group(1).strip() if m2 else '(未给出)'),
            rejections=rejs,
            raw_text=raw,
        )
    return parser


def _analysis_error(agent: AgentInstance, role_tag: Optional[str], e: Exception) -> CrossAnalysis:
    return CrossAnalysis(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        preferred_proposer_name='', preferred_reason='', rejections=[],
        raw_text='', error=str(e)[:200],
    )


def run_cross_analysis_round(
    *,
    question: str,
    proposals: List[Proposal],
    members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]],
    timeout_per_agent: int = 45,
    max_workers: int = 8,
) -> List[CrossAnalysis]:
    return _run_parallel(
        members,
        _build_analysis_prompt(question, proposals),
        _parse_analysis(proposals),
        _analysis_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
    )


# ============== 阶段 3: 沉默投票 ==============


_VOTE_RE_VOTED = re.compile(r'投票[:：]\s*(.+?)(?=\n|$)')
_VOTE_RE_REASON = re.compile(r'理由[:：]\s*(.+?)(?=\n|$)')
_VOTE_RE_CHANGED = re.compile(r'是否改变之前的偏好[:：]\s*(.+?)(?=\n|$)')


def _build_vote_prompt(question: str, proposals: List[Proposal],
                        analyses: List[CrossAnalysis]):
    proposals_text = _format_proposals_listing(proposals)
    name_to_analysis = {a.agent_id: a for a in analyses}

    def builder(agent: AgentInstance, role_tag: Optional[str]) -> List[LlmMessage]:
        own = next((p for p in proposals if p.agent_id == agent.id), None)
        own_analysis = name_to_analysis.get(agent.id)
        own_block = ''
        if own and not own.error:
            own_block = (
                f'\n\n## 你自己的方案\n'
                f'方案概要: {own.summary}\n'
                f'关键选择: {own.key_choices}\n'
                f'为什么: {own.rationale}\n'
            )
        prev_pref = ''
        if own_analysis and not own_analysis.error:
            prev_pref = (
                f'\n\n## 你之前的交叉分析倾向\n'
                f'偏好: {own_analysis.preferred_proposer_name}\n'
                f'理由: {own_analysis.preferred_reason}\n'
            )

        sys_parts = [_identity_block(agent)]
        rb = role_prompt_block(role_tag, silent_round=False)
        if rb:
            sys_parts.append(rb)

        sys_parts.append(f'''## 你的任务：投票（沉默轮独立投票）

基于全部方案 + 你的交叉分析,投出你最终的一票。
**当前是沉默投票阶段** — 你看不到其他人怎么投,他们也看不到你的。

# 全部方案
{proposals_text}{own_block}{prev_pref}

## 投票约束 — position lock
- 默认投你之前交叉分析里的偏好(包括投自己的方案)。
- 不要因为投少数派"心理压力大"就改变。
- 只有以下条件成立才合理改投：
  (1) 你重新审视后发现自己之前的偏好有具体硬伤
  (2) 综合权衡后另一个方案的整体收益明显更高
  否则坚持。

## 输出格式（严格,不要 markdown）

投票: <提出者名 — 你支持哪个方案>
理由: <一句话,≤30 字>
是否改变之前的偏好: 是 / 否（如果是,补一句具体改变的依据）''')
        return [
            LlmMessage(role='system', content='\n\n'.join([p for p in sys_parts if p])),
            LlmMessage(role='user', content=f'议题：{question}'),
        ]
    return builder


def _parse_vote(agent: AgentInstance, role_tag: Optional[str], raw: str) -> Vote:
    m1 = _VOTE_RE_VOTED.search(raw)
    m2 = _VOTE_RE_REASON.search(raw)
    m3 = _VOTE_RE_CHANGED.search(raw)
    voted = (m1.group(1).strip() if m1 else '').strip()
    # 去掉可能的 "— 你支持..." 这种说明部分,只取主体名字
    if '—' in voted:
        voted = voted.split('—')[0].strip()
    if '-' in voted and len(voted) > 8:
        voted = voted.split('-')[0].strip()
    if '/' in voted:
        voted = voted.split('/')[0].strip()
    if '的方案' in voted:
        voted = voted.split('的方案')[0].strip()
    changed_text = (m3.group(1).strip() if m3 else '').strip()
    is_changed = changed_text.startswith('是')
    change_basis = ''
    if is_changed:
        # "是,因为...." → 提取冒号 / 逗号后的部分
        for sep in ['：', ':', ',', '，']:
            if sep in changed_text:
                change_basis = changed_text.split(sep, 1)[1].strip()
                break
        if not change_basis and changed_text.startswith('是'):
            change_basis = changed_text[1:].lstrip('，,。 :：').strip() or '(未说明)'
    return Vote(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        voted_for_name=voted or '(未明确)',
        reason=(m2.group(1).strip() if m2 else '(未给出)'),
        changed_from_analysis=is_changed,
        change_basis=change_basis,
        raw_text=raw,
    )


def _vote_error(agent: AgentInstance, role_tag: Optional[str], e: Exception) -> Vote:
    return Vote(
        agent_id=agent.id, agent_name=agent.name, role=role_tag,
        voted_for_name='', reason='', changed_from_analysis=False, change_basis='',
        raw_text='', error=str(e)[:200],
    )


def run_silent_vote_round(
    *,
    question: str,
    proposals: List[Proposal],
    analyses: List[CrossAnalysis],
    members: List[Tuple[AgentInstance, AgentEndpoint, Optional[str]]],
    timeout_per_agent: int = 30,
    max_workers: int = 8,
) -> List[Vote]:
    return _run_parallel(
        members,
        _build_vote_prompt(question, proposals, analyses),
        _parse_vote,
        _vote_error,
        timeout_per_agent=timeout_per_agent,
        max_workers=max_workers,
    )


# ============== 唱票（pure 数据,不调 LLM）==============


def tally_votes(votes: List[Vote], proposals: List[Proposal]) -> Dict[str, int]:
    """投票计数。返回 {proposer_name: count}。"""
    valid_names = {p.agent_name for p in proposals}
    out: Dict[str, int] = {p.agent_name: 0 for p in proposals}
    for v in votes:
        if v.error:
            continue
        # 容错匹配:LLM 可能返回略不同的名字格式
        target = v.voted_for_name.strip()
        if target in valid_names:
            out[target] = out.get(target, 0) + 1
            continue
        # 模糊匹配:看哪个 valid name 是 target 的子串或包含 target
        match = next((n for n in valid_names if n in target or target in n), None)
        if match:
            out[match] = out.get(match, 0) + 1
    return out

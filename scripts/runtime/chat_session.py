"""群聊会话状态机：编排首席秘书决策 → agent 发言 → 投票 → 收口的完整循环。

每个群聊一个 ChatSessionRunner 实例，常驻线程跑循环。
对外通过事件总线（EventBus）推送实时进度，供 SSE 推到前端。
"""
from __future__ import annotations

import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from queue import Queue, Empty
from typing import Callable, Dict, List, Optional, Tuple

from .agent_loader import AgentInstance, list_agent_instances
from .bridge_discovery import AgentEndpoint, discover_endpoint
from .chat_store import (
    ChatMember, ChatMessage, ChatMeta,
    append_message, get_chat, list_messages, update_chat,
    add_overturned_proposal,
    archive_to_file,
)
from .host_caller import stream_agent_turn
from .llm_bridge import LlmMessage
from .moderator import (
    MODERATOR_ID, get_moderator_name,
    build_agent_chat_system_prompt,
    classify_user_message, generate_final_summary,
    assess_propose_homogeneity,  # v2.1.0 P1
)
from .repetition import RepetitionDetector
from .sealed_rounds import (
    Proposal, CrossAnalysis, Vote, ProposalEvaluation,
    ConsolidatedProposal, ConsolidationResult, MergeReview, DebateUtterance,
    run_proposal_round, run_cross_analysis_round, run_silent_vote_round,
    run_consolidate_round, consolidation_fallback,
    run_merge_review_round, run_consolidate_v2_round,
    run_debate_dynamic, run_stance_announcement_round,
    run_second_propose_round,  # v2.1.0 P1
    tally_votes,
)
from .user_info import UserInfo, get_user_info


# 自我保护阈值
DISCUSSION_LIMIT = 20  # 讨论模式下累计 LLM 调用上限
EXECUTE_MAX_FAILURES_PER_AGENT = 2
OVERTURN_LOCKOUT_S = 30.0  # 推翻后 30s 内拒绝 force_close,让新一轮 propose 起跑


def _is_creative_topic(question: str) -> bool:
    """v2.1.0 R3: 关键词检测议题是否为创意穷举类。
    委托给 sealed_rounds 的同名实现(它有 30+ 关键词的成熟列表)。"""
    try:
        from .sealed_rounds import _detect_creative_topic
        return _detect_creative_topic(question or '')
    except Exception:
        return False


def _has_creative_outputs(proposals: List[Proposal], question: str = '') -> bool:
    """v2.1.0 Bug[24]: 议题是创意穷举类(命名/文案/代码/候选清单),不能因 consolidate
    后只剩 1 个共识方向就跳过分析/讨论/投票 → 那样会把每 agent 列的具体候选揉压。

    v2.1.0 R3 修复: 之前只看 "agent 有没有填 output 字段" 误判 — 决策类议题里
    agent 也可能填 output(架构/策略库列表 etc)。改成双重判定:
        (议题关键词命中) AND (有人填了 output)
    两个条件都满足才算创意议题,避免决策议题被误走"继续走全流程"路径。
    """
    if not _is_creative_topic(question):
        return False
    return any(
        (p.output or '').strip() for p in proposals
        if not p.error and (p.summary or '').strip() and p.summary != '(未给出)'
    )


def _proposal_from_dict(d: dict) -> Proposal:
    return Proposal(
        agent_id=d.get('agent_id', ''), agent_name=d.get('agent_name', ''),
        role=d.get('role'),
        summary=d.get('summary', ''),
        key_choices=d.get('key_choices', ''),
        rationale=d.get('rationale', ''),
        raw_text=d.get('raw_text', ''),
        output=d.get('output', ''),  # v2.1.0 Bug[23]: 老 history 没此字段时回退空串
        error=d.get('error'),
    )


def _analysis_from_dict(d: dict) -> CrossAnalysis:
    evals = [ProposalEvaluation(**e) if isinstance(e, dict) else e
             for e in d.get('evaluations', [])]
    return CrossAnalysis(
        agent_id=d.get('agent_id', ''), agent_name=d.get('agent_name', ''),
        role=d.get('role'),
        preferred_cid=d.get('preferred_cid', ''),
        preferred_label=d.get('preferred_label', ''),
        preferred_reason=d.get('preferred_reason', ''),
        evaluations=evals,
        raw_text=d.get('raw_text', ''),
        error=d.get('error'),
    )


def _stance_to_votes(stance_utterances, consolidated) -> List[Vote]:
    """v2.1.0 方案 B: 把参与辩论者的 stance(末尾 [支持 C#])转成 Vote,作为预计算票传给 phase_vote。

    每条 stance 已经表达了"经过讨论后我支持哪个 cid + 理由(被谁说服/为何维持)"——
    这本质上就是投票,不需要再让他们独立投一次。
    """
    cid_to_concept = {c.cid: c.concept for c in consolidated}
    votes: List[Vote] = []
    for u in stance_utterances:
        if getattr(u, 'error', None):
            continue
        cid = getattr(u, 'supports_cid', None)
        if not cid or cid not in cid_to_concept:
            continue
        text = (u.text or '').strip()
        votes.append(Vote(
            agent_id=u.agent_id,
            agent_name=u.agent_name,
            role=getattr(u, 'role', None),
            voted_for_cid=cid,
            voted_for_label=cid_to_concept.get(cid, ''),
            reason=text[:120],  # stance 文字本身就是带理由的表态
            changed_from_analysis=False,
            change_basis='',
            raw_text=text,
            error=None,
            origin='stance',
        ))
    return votes


def _vote_origin_summary(votes: List[Vote]) -> dict:
    stance = [v for v in votes if not v.error and getattr(v, 'origin', '') == 'stance']
    silent = [v for v in votes if not v.error and getattr(v, 'origin', 'silent') != 'stance']
    return {
        'stance_count': len(stance),
        'silent_count': len(silent),
        'stance_agents': [v.agent_name for v in stance],
        'silent_agents': [v.agent_name for v in silent],
    }


def _vote_from_dict(d: dict) -> Vote:
    return Vote(
        agent_id=d.get('agent_id', ''), agent_name=d.get('agent_name', ''),
        role=d.get('role'),
        voted_for_cid=d.get('voted_for_cid', ''),
        voted_for_label=d.get('voted_for_label', ''),
        reason=d.get('reason', ''),
        changed_from_analysis=bool(d.get('changed_from_analysis', False)),
        change_basis=d.get('change_basis', ''),
        raw_text=d.get('raw_text', ''),
        error=d.get('error'),
        origin=d.get('origin', 'silent'),  # v2.1.0
    )


def _consolidated_from_dict(d: dict) -> ConsolidatedProposal:
    return ConsolidatedProposal(
        cid=d.get('cid', ''),
        concept=d.get('concept', ''),
        key_choices=d.get('key_choices', ''),
        rationale=d.get('rationale', ''),
        merged_proposer_names=list(d.get('merged_proposer_names') or []),
        distinctive_axis=d.get('distinctive_axis', ''),
        fallback=bool(d.get('fallback', False)),
        source_summary=d.get('source_summary', ''),
        source_key_choices=d.get('source_key_choices', ''),
        source_rationale=d.get('source_rationale', ''),
        source_output=d.get('source_output', ''),
    )


def _review_from_dict(d: dict) -> MergeReview:
    return MergeReview(
        agent_id=d.get('agent_id', ''),
        agent_name=d.get('agent_name', ''),
        role=d.get('role'),
        accept=bool(d.get('accept', True)),
        review_text=d.get('review_text', ''),
        raw_text=d.get('raw_text', ''),
        error=d.get('error'),
    )


def _debate_from_dict(d: dict) -> DebateUtterance:
    return DebateUtterance(
        agent_id=d.get('agent_id', ''),
        agent_name=d.get('agent_name', ''),
        role=d.get('role'),
        round_num=int(d.get('round_num', 0)),
        supports_cid=d.get('supports_cid', ''),
        supports_label=d.get('supports_label', ''),
        text=d.get('text', ''),
        raw_text=d.get('raw_text', ''),
        error=d.get('error'),
    )


def _texts_too_similar(a: str, b: str, threshold: float = 0.5) -> bool:
    """简易相似度（Jaccard on chars）；用于判断 say_to_user 与 instruction 是否重复。"""
    import re as _re
    aa = set(_re.findall(r'\w+|[一-龥]', (a or '').lower()))
    bb = set(_re.findall(r'\w+|[一-龥]', (b or '').lower()))
    if not aa or not bb:
        return False
    inter = len(aa & bb)
    union = len(aa | bb)
    return (inter / union) >= threshold if union else False


@dataclass
class ChatEvent:
    """SSE 推送的单个事件。"""
    type: str  # message_start / message_chunk / message_end / chat_state / error / system_notice
    chat_id: str
    payload: dict = field(default_factory=dict)


class EventBus:
    """简单的事件总线：订阅 + 发布，用于 SSE 长连接。"""
    def __init__(self):
        self._subscribers: Dict[str, Queue] = {}
        self._lock = threading.Lock()

    def subscribe(self) -> tuple[str, Queue]:
        sid = uuid.uuid4().hex[:12]
        q: Queue = Queue(maxsize=2000)
        with self._lock:
            self._subscribers[sid] = q
        return sid, q

    def unsubscribe(self, sid: str) -> None:
        with self._lock:
            self._subscribers.pop(sid, None)

    def publish(self, event: ChatEvent) -> None:
        with self._lock:
            for q in list(self._subscribers.values()):
                try:
                    q.put_nowait(event)
                except Exception:
                    pass

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)


# ---- 全局 session 注册表 ----

_sessions: Dict[str, 'ChatSessionRunner'] = {}
_sessions_lock = threading.Lock()


def get_or_create_session(chat_id: str, bus: EventBus) -> 'ChatSessionRunner':
    with _sessions_lock:
        if chat_id in _sessions:
            return _sessions[chat_id]
        runner = ChatSessionRunner(chat_id=chat_id, bus=bus)
        _sessions[chat_id] = runner
        return runner


def stop_session(chat_id: str) -> None:
    with _sessions_lock:
        runner = _sessions.pop(chat_id, None)
    if runner:
        runner.stop()


# ---- 核心 runner ----

class ChatSessionRunner:
    def __init__(self, chat_id: str, bus: EventBus):
        self.chat_id = chat_id
        self.bus = bus
        self._task_queue: Queue = Queue()
        self._stopping = False
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._discussion_calls = 0
        self._next_warning_threshold = DISCUSSION_LIMIT  # 提示后会 +20，不会反复打扰
        self._failures_per_agent: Dict[str, int] = {}
        self._repetition = RepetitionDetector(window=6, similarity_threshold=0.7, repeat_count=3)
        self._endpoint: Optional[AgentEndpoint] = None
        self._user_info: UserInfo = get_user_info()
        self._all_agents: List[AgentInstance] = list_agent_instances()
        # 中断 / 用户插话信号
        self._user_just_spoke = threading.Event()  # 用户刚发了消息 → 进行中的 agent 流应立即收尾
        self._cancel_current = threading.Event()   # 用户点了"停止当前轮"
        self._schedule_in_progress = threading.Event()  # _loop 正在跑 _schedule_next_turn
        self._pending_user_trigger: Optional[str] = None  # 用户插话时若 schedule 在跑，记下等中断后再 put
        self._pending_user_lock = threading.Lock()
        # v1.6.1 自由讨论达到 20 条上限后,首席秘书等用户回复"继续"或"投票" — 这里暂存继续路由所需的 payload
        self._pending_continue_payload: Optional[dict] = None
        # v1.6.0 推翻时刻:在此后 OVERTURN_LOCKOUT_S 内拒绝 force_close,避免 race condition 把刚推翻的方案再当 final 收掉
        self._overturn_at: float = 0.0
        # v1.3 决策协议:每条新用户消息都走 classify(首席秘书决定是否触发完整流水线),
        # 不需要 chat 级别的 silent_round_done 标志了。
        self._thread.start()

    # ---- 公共 API ----

    def submit_user_message(self, text: str, attachments: Optional[List[dict]] = None,
                            mention: Optional[str] = None) -> ChatMessage:
        """用户发送消息（在群里说话）。

        关键设计：用户的消息永远是最高优先级。
        1. 立即标记 _user_just_spoke → 正在 stream 的 agent 会提前收尾
        2. 清空 _task_queue 中残留的 schedule 任务（避免首席秘书沿旧路径继续）
        3. 如果群已收口/暂停，自动恢复 active
        4. 首席秘书立即被 schedule，且会在 prompt 里看到"用户刚说话了"的强提示
        """
        meta = get_chat(self.chat_id)
        was_closed = bool(meta and meta.final_summary)
        was_paused = bool(meta and meta.paused)

        if meta:
            changed = False
            if meta.final_summary:
                meta.final_summary = ''
                changed = True
            if meta.paused:
                meta.paused = False  # 用户发新消息 → 自动取消暂停
                changed = True
            if meta.status != 'active':
                meta.status = 'active'
                changed = True
            if changed:
                update_chat(meta)
            if was_closed:
                self._discussion_calls = 0
                self._next_warning_threshold = DISCUSSION_LIMIT
                self._repetition.reset()

        # 关键：通知正在跑的 agent stream 立即收尾
        self._user_just_spoke.set()

        # 清空残留的 schedule（避免在用户说话前的旧任务被处理）
        try:
            while True:
                self._task_queue.get_nowait()
        except Empty:
            pass

        msg = ChatMessage(
            id='', chat_id=self.chat_id, role='user',
            sender_id='user', sender_name=self._user_info.nickname,
            mentioned=[mention] if mention else [MODERATOR_ID],
            text=text,
            attachments=attachments or [],
            kind='message',
            timestamp=time.time(),
        )
        msg = append_message(self.chat_id, msg)
        self._publish_message_event(msg, finalized=True)

        # 给首席秘书强提示：用户刚说话，是最高优先级，必须先识别意图
        hints = []
        if was_paused:
            hints.append('（讨论原本是暂停状态；用户的新消息已自动取消暂停）')
        if was_closed:
            hints.append('（讨论原本已经收口；用户的新消息要求重新进入讨论态）')
        trigger = (
            f'⚠️ 用户刚发送了一条新消息（最高优先级）。请阅读 history 末尾的用户消息，'
            f'识别 ta 的真实意图（控制指令？新需求？补充信息？反驳？），'
            f'优先响应用户的意图，**不要**沿之前的既定路径继续推进。'
            f'{"".join(hints)}'
        )

        # v2.1.0 中断恢复 — 如果上一条系统通知是后台错误(LLM/网络/限流挂了),
        # 且用户回复包含"继续/重试/再试"等关键词,绕过 classify 直接按 history 续跑。
        # 避免 classify 把"继续"误判成 continue_debate 然后撞上空 pending_continue_payload。
        if self._try_resume_after_error(text):
            return msg

        # v1.6.1 自由讨论达到 20 条上限后,首席秘书问用户"继续/投票" — 优先处理这个分支
        pending = getattr(self, '_pending_continue_payload', None)
        if pending is not None:
            self._pending_continue_payload = None  # 消费掉
            stripped = text.strip()
            if any(kw in stripped for kw in ['继续', '再来', '再讨论', '继续讨论', '继续辩', 'continue']):
                # 重启 debate, 带 prior_debate_utterances
                self._publish_system_notice('继续自由讨论(此前已 20 条,继续到上限再问一次)...')
                resume_payload = dict(pending)
                resume_payload['prior_debate_utterances'] = pending.get('debate_utterances', [])
                resume_payload.pop('debate_utterances', None)
                self._task_queue.put(('phase_debate', resume_payload))
            else:
                # 任何其他输入 → 走 stance_announcement → 投票
                self._publish_system_notice(f'收到"{stripped[:20]}",讨论收尾,各专家向首席秘书表态最终立场...')
                # 用户选投票时跑一轮 stance_announcement(讨论收尾),再进 vote
                self._task_queue.put(('phase_stance_then_vote', pending))
            return msg

        # —— v1.3 任务分发 ——
        # 1) 用户消息显式 @ 了单个非首席秘书的专家 → 走 relay,直接让那位专家回(旁路首席秘书)
        # 2) 否则 → 走 classify,让首席秘书决定是 start_protocol(进 5 阶段) 还是 direct_answer
        #
        # 注：trigger 这个变量在 v1.3 没有用了(首席秘书不再做 dispatcher),保留只是为了
        # 兼容现有事件流上对"插话提示"的语义,future 可清理。
        _ = trigger
        target_agent_id = self._detect_direct_relay_target(text, meta)
        if target_agent_id:
            self._task_queue.put(('relay', {
                'agent_id': target_agent_id, 'question': text,
            }))
        else:
            self._task_queue.put(('classify', {'question': text}))
        return msg

    # v2.1.0 中断恢复
    _RESUME_KEYWORDS = ('继续', '重试', '再试', '再来一次', '接着', '接续', 'retry', 'resume')
    _ERROR_MARKERS = ('后台错误', 'urlopen', 'Errno 51', 'Errno 50', 'Errno 60', 'Errno 65',
                      'unauthorized', '401', '402', '429', '500', '502', '503', '504',
                      'timeout', 'TimeoutError', 'ConnectionError',
                      '积分不足', '余额不足', '配额', 'quota', 'rate limit')

    def _last_system_error_in_history(self) -> Optional[str]:
        """v2.1.1 重设计: 不再依赖"最末消息 kind/role"判断,改用 chat 整体状态:
        - chat 已收口(有 final_summary) → return None,不该 resume
        - 否则在最近 50 条里倒序找 system_notice 错误标记
        - 直到撞到 final_summary / vote_panel (表示流程已推进过了)就停

        这样设计:即使用户多次发"继续"被 LLM 中间直答几次,只要 chat 状态实际仍在
        错误暂停中(没收口、没出 vote_panel),后续"继续"仍能正确触发 resume。
        """
        meta = get_chat(self.chat_id)
        # 已 final → 不该 resume(可能用户发"继续"想推翻或追问,应走 classify 路径)
        if meta and getattr(meta, 'final_summary', ''):
            return None
        msgs = list_messages(self.chat_id)
        look = msgs[-50:]
        # 跳过末尾最新的 user message(就是触发本次 resume 检测的那条本身)
        if look and look[-1].sender_id == 'user' and look[-1].kind == 'message':
            look = look[:-1]
        for m in reversed(look):
            # 撞到流程"已推进到 vote/final"的 panel → 说明已不在错误暂停状态
            if m.kind in ('vote_panel', 'final_summary'):
                return None
            if m.kind != 'system_notice':
                continue
            txt = m.text or ''
            if any(mark in txt for mark in self._ERROR_MARKERS):
                return txt
        return None

    def _try_resume_after_error(self, user_text: str) -> bool:
        """中断恢复:user 说"继续/重试"且上一条系统通知是后台错误 → 直接按 history 续跑。
        返回 True 表示已处理,跳过 classify。"""
        if not user_text:
            return False
        stripped = user_text.strip()
        # 长消息(>30 字)大概率是真新指令,不走 resume
        if len(stripped) > 30:
            return False
        if not any(kw in stripped for kw in self._RESUME_KEYWORDS):
            return False
        err_text = self._last_system_error_in_history()
        if not err_text:
            return False

        # 上次确实因错误中断 + 用户要继续 → 看 history 决定续跑哪个阶段
        meta = get_chat(self.chat_id)
        if not meta:
            return False
        msgs = list_messages(self.chat_id)

        # 判定流水线最近进展(看最后一次 panel 类型;同时检查 proposal_panel 里的方案是否全 error)
        last_panel_kind = None
        last_proposal_panel_msg = None
        for m in reversed(msgs):
            if m.kind in ('proposal_panel', 'consolidated_panel', 'merge_review_panel',
                          'analysis_panel', 'vote_panel'):
                last_panel_kind = m.kind
                if m.kind == 'proposal_panel':
                    last_proposal_panel_msg = m
                break

        # 检查最新 proposal_panel 里是否全 error(LLM 调用全失败的典型断点)
        proposals_all_failed = False
        if last_proposal_panel_msg and last_proposal_panel_msg.extra:
            props = last_proposal_panel_msg.extra.get('proposals') or []
            if props:
                valid = [p for p in props if not p.get('error') and (p.get('summary') or '') not in ('', '(未给出)')]
                proposals_all_failed = (len(valid) == 0)

        question = meta.initial_topic or '用户请求继续上次中断的讨论'

        # 决策:
        # a) 没有任何 panel / proposal 全失败 → 重新跑 phase_proposal
        # b) 有 vote_panel → 续 phase_summary (final_summary 失败这种 chat [1] 场景)
        # c) 有 analysis_panel → 复用 request_vote 路径(它会走 phase_vote 或 phase_stance_then_vote)
        # d) 有 proposal/consolidated/review panel → 复用 request_vote 路径(它会补 analysis)
        if last_panel_kind is None or proposals_all_failed:
            self._publish_system_notice(
                f'检测到上次{("初始方案阶段全部失败" if proposals_all_failed else "中断在最早阶段")},'
                f'按"继续"指令重新启动方案阶段...'
            )
            self._task_queue.put(('phase_proposal', {'question': question}))
            return True

        if last_panel_kind == 'vote_panel':
            # 已经投完票,只缺 final_summary → 复用 force_close 路径
            self._publish_system_notice('检测到上次中断在最终汇总阶段,按"继续"重新生成最终判断...')
            # 直接复用 _collect_latest_pipeline_data + push phase_summary
            proposals, analyses, votes, tally = self._collect_latest_pipeline_data()
            consolidated_panel = next((m for m in reversed(msgs)
                                       if m.kind == 'consolidated_panel' and m.extra), None)
            consolidated_list = (consolidated_panel.extra.get('consolidated') or []) if consolidated_panel else []
            self._task_queue.put(('phase_summary', {
                'question': question,
                'proposals': proposals,
                'consolidated': consolidated_list,
                'analyses': analyses,
                'votes': votes,
                'tally': tally,
                'unanimous': False,
            }))
            return True

        # 中段断点 → 借 request_vote 的 history-aware 续跑(它已经覆盖了多个分支)
        self._publish_system_notice('检测到上次流程中断,按"继续"按 history 续跑后续阶段...')
        self.request_vote()
        return True

    def _detect_direct_relay_target(self, text: str, meta: Optional[ChatMeta]) -> Optional[str]:
        """如果用户消息显式 @ 了某一个**单个非首席秘书专家**,返回那个 agent_id;否则 None。

        多 @ / @所有人 / @首席秘书/ 没 @ → 都返回 None,走正常 classify。
        """
        if not text or not meta:
            return None
        # 收集消息里所有 @专家名 的命中
        candidates: List[str] = []
        for m in meta.members:
            if m.is_moderator:
                continue
            if not m.name:
                continue
            # 简单匹配:@<name> 或 @<name>(后面紧跟空格/标点/换行)
            if f'@{m.name}' in text:
                candidates.append(m.agent_id)
        return candidates[0] if len(candidates) == 1 else None

    # ---- 暂停 / 继续 / 强制中断 ----

    def pause(self) -> None:
        meta = get_chat(self.chat_id)
        if meta:
            meta.paused = True
            update_chat(meta)
        # 让正在跑的 agent stream 立即收尾
        self._user_just_spoke.set()
        try:
            while True:
                self._task_queue.get_nowait()
        except Empty:
            pass
        self._publish_system_notice('⏸️ 讨论已暂停。点击"继续"恢复，或发新消息直接恢复并响应新指令。')

    def resume(self) -> None:
        meta = get_chat(self.chat_id)
        if meta:
            meta.paused = False
            update_chat(meta)
        self._publish_system_notice('▶️ 已恢复讨论。')
        # v1.3：恢复 = 让首席秘书重新分类(看用户是不是要继续推进议题还是要换路径)
        self._task_queue.put(('classify', {'question': '用户刚恢复讨论。请基于历史上下文判断是否需要进入新一轮决策协议。'}))

    def cancel_current(self) -> None:
        """强制中断当前正在 stream 的 agent 输出。"""
        self._cancel_current.set()
        self._user_just_spoke.set()
        self._publish_system_notice('⏹️ 已请求中断当前轮次。')

    def request_vote(self) -> None:
        """用户主动按"开始投票"按钮。

        v2.1.0 修正: 不再粗暴 push phase_proposal 重头来。看 chat 现状路由:
          - 有 analyses(已分析完) → 直接 phase_vote
          - 有 debate_utterance + analyses(讨论模式中) → phase_stance_then_vote(先表态再投)
          - 有 proposals 无 analyses → phase_analysis(走完分析自然进投票)
          - 都没有 → phase_proposal(初始议题)

        v2.1.0 B1: 进入此路径表示用户已主动收口当前讨论, 清掉 _pending_continue_payload
        防止下一条用户消息又被错误消费走 phase_stance_then_vote。
        """
        self._pending_continue_payload = None
        meta = get_chat(self.chat_id)
        if not meta:
            return
        # v2.1.0: freestyle 模式下,如果没在跑协议(无 proposal/analysis/debate panel),
        # 拒绝触发 phase_proposal — 否则会破坏自由讨论体验,强行启动决策流程
        msgs = list_messages(self.chat_id)
        has_any_panel = any(
            m.kind in ('proposal_panel', 'consolidated_panel', 'analysis_panel', 'debate_utterance')
            for m in msgs
        )
        if meta.discussion_kind == 'freestyle' and not has_any_panel:
            self._publish_system_notice(
                '⚠️ 当前是自由讨论模式,还没在跑任务。"开始投票"对闲聊没意义。'
                '如果你有具体任务想让群里专家决策,直接说出来,系统会自动切到协议模式跑流程。'
            )
            return
        question = meta.initial_topic or '用户请求开始投票'
        proposals, analyses, votes, tally = self._collect_latest_pipeline_data()
        # 还要看是否在 debate 阶段(有 debate_utterance)
        has_debate = any(m.kind == 'debate_utterance' for m in msgs)
        consolidated_panel = next((m for m in reversed(msgs) if m.kind == 'consolidated_panel' and m.extra), None)
        consolidated_list = (consolidated_panel.extra.get('consolidated') or []) if consolidated_panel else []

        if analyses and consolidated_list:
            if has_debate:
                # 互怼/研讨已开始 → 先 stance 再 vote
                self._task_queue.put(('phase_stance_then_vote', {
                    'question': question,
                    'proposals': proposals,
                    'consolidated': consolidated_list,
                    'analyses': analyses,
                    'debate_utterances': [],  # stance_announcement 内部会再 collect
                }))
                self._publish_system_notice('收到"开始投票" — 让专家最终表态后进入投票...')
            else:
                # analysis 完了但还没辩论 → 直接 vote
                self._task_queue.put(('phase_vote', {
                    'question': question,
                    'proposals': proposals,
                    'consolidated': consolidated_list,
                    'analyses': analyses,
                    'debate_utterances': [],
                }))
                self._publish_system_notice('收到"开始投票" — 直接进入投票阶段...')
        elif proposals and consolidated_list:
            # 有方案没分析 → 走 analysis,后续自然进 vote
            self._task_queue.put(('phase_analysis', {
                'question': question,
                'proposals': proposals,
                'consolidated': consolidated_list,
            }))
            self._publish_system_notice('收到"开始投票" — 但还缺交叉分析,先补分析再投票...')
        else:
            # 完全没数据,只能重头开
            self._task_queue.put(('phase_proposal', {'question': question}))

    def request_force_close(self) -> None:
        """用户主动按"采纳当前讨论"按钮,要求立即出最终汇总。

        v1.3：直接基于群里已有的 proposal/analysis/vote 历史走 phase_summary。
        如果历史里没有完整的流水线产物,phase_summary 会用空数据生成一个简短汇总。
        v1.6.0: 推翻后 OVERTURN_LOCKOUT_S 内拒绝执行,避免新一轮 propose 还没起跑就被旧 pipeline 收掉。
        v2.1.0 B1: 同 request_vote, 清 _pending_continue_payload。
        """
        self._pending_continue_payload = None
        meta = get_chat(self.chat_id)
        if not meta:
            return
        # v2.1.0: freestyle + 无任务面板 → 拒绝(同 request_vote)
        msgs_pre = list_messages(self.chat_id)
        if meta.discussion_kind == 'freestyle' and not any(
            m.kind in ('proposal_panel', 'consolidated_panel', 'analysis_panel', 'debate_utterance')
            for m in msgs_pre
        ):
            self._publish_system_notice(
                '⚠️ 自由讨论模式下当前没在跑任务,"采纳当前讨论"对闲聊没意义。'
                '如果有任务诉求,直接说出来即可。'
            )
            return
        if self._overturn_at and time.time() - self._overturn_at < OVERTURN_LOCKOUT_S:
            remain = int(OVERTURN_LOCKOUT_S - (time.time() - self._overturn_at))
            notice = ChatMessage(
                id='', chat_id=self.chat_id, role='system',
                sender_id='system', sender_name='系统',
                text=f'刚刚推翻了上一轮,请等新一轮专家讨论起跑(约 {remain} 秒后可再次采纳)',
                kind='system_notice',
            )
            notice = append_message(self.chat_id, notice)
            self._publish_message_event(notice, finalized=True)
            return
        # 从历史里捞最近一次流水线的产物(如果有的话)
        proposals, analyses, votes, tally = self._collect_latest_pipeline_data()
        question = meta.initial_topic
        self._task_queue.put(('phase_summary', {
            'question': question,
            'proposals': proposals, 'analyses': analyses,
            'votes': votes, 'tally': tally,
        }))

    def request_overturn(self) -> None:
        """用户推翻投票结果 — 重启一轮决策协议,要求新方向。"""
        # v2.1.0 B1: 推翻 = 抛弃旧流程数据,旧的 _pending_continue_payload 一并失效
        self._pending_continue_payload = None
        meta = get_chat(self.chat_id)
        # v2.1.0: 没 final 也不在跑协议时拒绝(尤其 freestyle 状态);否则会无意义触发 phase_proposal
        if meta and not meta.final_summary:
            msgs_pre = list_messages(self.chat_id)
            has_any_panel = any(
                m.kind in ('proposal_panel', 'consolidated_panel', 'analysis_panel', 'debate_utterance')
                for m in msgs_pre
            )
            if not has_any_panel:
                self._publish_system_notice(
                    '⚠️ 当前没有 final 结论或正在跑的讨论可供"推翻"。如果想发起新议题,直接说出来即可。'
                )
                return
        if meta and meta.final_summary:
            add_overturned_proposal(self.chat_id, {
                'recommended_plan': meta.final_summary,
                'vote_round': meta.vote_round,
            })
            self._publish_system_notice(
                f'上一轮结论已标记为历史结论（第 {meta.vote_round or 1} 轮）,正在重新讨论新方向...'
            )
            meta.final_summary = ''
            meta.status = 'active'
            update_chat(meta)
        self._overturn_at = time.time()  # v1.6.0: 锁定窗口起点,见 OVERTURN_LOCKOUT_S
        question = (meta.initial_topic if meta else '') + '\n\n（用户推翻了上一轮方案,请所有专家提出方向上明显不同于已推翻方案的新方案）'
        self._task_queue.put(('phase_proposal', {'question': question}))

    def _collect_late_join_ids(self, meta) -> set:
        """v2.1.0 R2: 找出"上一次 proposal_panel 之后才加入"的成员 agent_id 集合。
        review/analysis/debate/vote 用此集合放行中途加入者 + 给他们专用 prompt。
        """
        msgs = list_messages(self.chat_id)
        last_propose_ts = 0.0
        for m in reversed(msgs):
            if m.kind == 'proposal_panel':
                last_propose_ts = m.timestamp
                break
        if last_propose_ts == 0:
            return set()
        return {
            mem.agent_id for mem in (meta.members or [])
            if not mem.is_moderator and (mem.joined_at or 0) > last_propose_ts
        }

    def _collect_latest_pipeline_data(self):
        """从 chat history 倒序找最近一次完整流水线的 proposal/analysis/vote/tally。
        如果不完整,缺的字段返空 list/dict。供 force_close 用。
        """
        msgs = list_messages(self.chat_id)
        proposals: list = []
        analyses: list = []
        votes: list = []
        tally: dict = {}
        # 倒序,找到最近一次的 panel 消息(优先用 panel,因为它的 extra 是聚合的)
        for m in reversed(msgs):
            if m.kind == 'vote_panel' and m.extra:
                votes = m.extra.get('votes') or []
                tally = m.extra.get('tally') or {}
            elif m.kind == 'analysis_panel' and m.extra:
                analyses = m.extra.get('analyses') or []
            elif m.kind == 'proposal_panel' and m.extra:
                proposals = m.extra.get('proposals') or []
            if proposals and analyses and votes:
                break
        return proposals, analyses, votes, tally

    def kick_member(self, agent_id: str) -> None:
        meta = get_chat(self.chat_id)
        if not meta:
            return
        # v2.1.0: filter 前先拿 display name, 否则 system_notice 只能拼裸 agent_id
        kicked_member = next((m for m in meta.members if m.agent_id == agent_id), None)
        display_name = kicked_member.name if kicked_member else agent_id
        meta.members = [m for m in meta.members if m.agent_id != agent_id]
        update_chat(meta)
        notice = ChatMessage(
            id='', chat_id=self.chat_id, role='system',
            sender_id='system', sender_name='系统',
            text=f'已将 {display_name} 移出群聊',
            kind='system_notice',
        )
        notice = append_message(self.chat_id, notice)
        self._publish_message_event(notice, finalized=True)

    def invite_member(self, agent_id: str, model_override: Optional[str] = None) -> bool:
        meta = get_chat(self.chat_id)
        if not meta:
            return False
        if any(m.agent_id == agent_id for m in meta.members):
            return False
        # v2.1.0: 实时 list 而非用启动时 cache (self._all_agents) — 用户在 audioclaw
        # 客户端改了 IDENTITY.md 后, daemon 缓存里仍是旧名字, 邀请显示会用旧名
        current_agents = list_agent_instances()
        agent = next((a for a in current_agents if a.id == agent_id), None)
        if agent is None:
            return False
        meta.members.append(ChatMember(
            agent_id=agent.id, name=agent.name,
            avatar_filename=agent.avatar_filename,
            model_override=model_override or None,
            joined_at=time.time(),  # v2.1.0 R2: 记录加入时刻,用于区分初始成员/中途加入
        ))
        update_chat(meta)
        notice = ChatMessage(
            id='', chat_id=self.chat_id, role='system',
            sender_id='system', sender_name='系统',
            text=f'agent {agent.name} 已加入群聊',
            kind='system_notice',
        )
        notice = append_message(self.chat_id, notice)
        self._publish_message_event(notice, finalized=True)
        return True

    def archive_summary(self, target_agent_id: Optional[str] = None) -> str:
        """把最终汇总归档到群聊目录的 archived.md。"""
        meta = get_chat(self.chat_id)
        if not meta or not meta.final_summary:
            return ''
        path = archive_to_file(self.chat_id, meta.final_summary)
        notice = ChatMessage(
            id='', chat_id=self.chat_id, role='system',
            sender_id='system', sender_name='系统',
            text=f'最终结论已归档到: {path}',
            kind='system_notice',
        )
        notice = append_message(self.chat_id, notice)
        self._publish_message_event(notice, finalized=True)
        return path

    def stop(self) -> None:
        self._stopping = True
        self._task_queue.put(('quit', None))

    def is_running(self) -> bool:
        return self._schedule_in_progress.is_set() or self._task_queue.qsize() > 0

    # ---- 内部循环 ----

    def _loop(self) -> None:
        # v1.6.1 协议:
        # classify → phase_proposal → phase_consolidate (v1) → phase_review →
        # phase_consolidate_v2 (only if 异议) → phase_analysis →
        #   [phase_debate (only if debate_enabled & 有分歧)] →
        #   phase_vote → phase_summary
        # relay 用于用户直接 @ 单个 agent 的旁路场景
        protocol_actions = {
            'classify', 'phase_proposal',
            'phase_consolidate', 'phase_review', 'phase_consolidate_v2',
            'phase_analysis', 'phase_debate', 'phase_stance_then_vote',
            'phase_vote', 'phase_summary', 'relay',
        }
        while not self._stopping:
            try:
                action, payload = self._task_queue.get(timeout=1.0)
            except Empty:
                continue
            if action == 'quit':
                return

            handler = {
                'classify': self._handle_classify,
                'phase_proposal': self._handle_phase_proposal,
                'phase_consolidate': self._handle_phase_consolidate,
                'phase_review': self._handle_phase_review,
                'phase_consolidate_v2': self._handle_phase_consolidate_v2,
                'phase_analysis': self._handle_phase_analysis,
                'phase_debate': self._handle_phase_debate,
                'phase_stance_then_vote': self._handle_phase_stance_then_vote,
                'phase_vote': self._handle_phase_vote,
                'phase_summary': self._handle_phase_summary,
                'relay': self._handle_relay,
                'freestyle_chitchat': self._handle_freestyle_chitchat,  # v2.1.0
            }.get(action)

            if handler is None:
                self._publish_error(f'未知任务类型: {action}', '')
                continue

            self._schedule_in_progress.set()
            self._publish_running_state(True)
            try:
                handler(payload)
            except Exception as e:
                self._publish_error(f'[{action}] {e}', traceback.format_exc())
            finally:
                self._schedule_in_progress.clear()
                has_more = any(
                    self._task_queue.queue[i][0] in protocol_actions  # type: ignore[attr-defined]
                    for i in range(self._task_queue.qsize())
                ) if self._task_queue.qsize() else False
                if not has_more:
                    self._publish_running_state(False)

    def _publish_running_state(self, running: bool) -> None:
        self._publish_event(ChatEvent(
            type='chat_state',
            chat_id=self.chat_id,
            payload={'running': running},
        ))

    def _ensure_endpoint(self) -> AgentEndpoint:
        # 每次都重新探测：audioclaw 重登 / token 刷新后能立即拿到新 endpoint
        ep = discover_endpoint()
        if ep is None:
            raise RuntimeError(
                'LLM endpoint 未发现：请确保已登录 AudioClaw（24h 内），'
                '或设置 CLAW_AGENT_BASE_URL+CLAW_AGENT_API_KEY，'
                '或设置 SENSEAUDIO_API_KEY'
            )
        self._endpoint = ep
        return ep

    def _moderator_endpoint(self) -> AgentEndpoint:
        """首席秘书调 LLM 用的 endpoint：base / api_key 跟全局共享，model 走首席秘书设置。"""
        from .secretary_store import get_secretary, DEFAULT_MODEL
        ep = self._ensure_endpoint()
        sec = get_secretary()
        target_model = (sec.effective_model if sec else DEFAULT_MODEL)
        return ep.with_model(target_model)

    def _expert_endpoint(self, agent_id: str, meta: ChatMeta) -> AgentEndpoint:
        """专家 agent 调 LLM 用的 endpoint：model 走该成员的 model_override；
        没设就回退到 audioclaw 全局 endpoint.model。"""
        ep = self._ensure_endpoint()
        member = next((m for m in meta.members if m.agent_id == agent_id), None)
        if member is None or not member.model_override:
            return ep
        return ep.with_model(member.model_override)

    # ============================================================
    # v1.3 决策协议 — 沉默并发流水线
    # classify → phase_proposal → phase_analysis → phase_vote → phase_summary
    # ============================================================

    def _resolve_silent_members(self, meta: ChatMeta):
        """为 sealed parallel rounds 准备 (agent, endpoint, role_tag) 三元组列表。
        过滤掉首席秘书和找不到 agent_loader 实例的成员。"""
        member_agents = self._resolve_members(meta)
        out = []
        for ag in member_agents:
            ep = self._expert_endpoint(ag.id, meta)
            mb = next((m for m in meta.members if m.agent_id == ag.id), None)
            role_tag = mb.discussion_role if mb else None
            out.append((ag, ep, role_tag))
        return out

    def _safe_concurrency(self, meta: ChatMeta, members) -> Tuple[int, float]:
        """根据 chat 的模型多样性返回 (max_workers, submit_stagger_s)。

        关键工程考虑:**单模型 chat 所有 agent 共用同一上游 LLM 网关**,
        N 并发瞬间打过去会被该网关限流(实测 Doubao/火山 网关在 6 并发下
        50%+ 调用失败)。多模型 chat 则分流到不同上游(senseaudio/deepseek/
        kimi/qwen/minimax/glm),并发无瓶颈。

        策略:
          - 模型多样性 ≥ 3 个不同上游:max_workers=8 / stagger=0.3(默认)
          - 多样性 1-2 + agent < 6 :max_workers=2 / stagger=0.8(近串行,大间隔)
          - 多样性 1-2 + agent ≥ 6 :max_workers=3 / stagger=0.5(单阶段从 ~40s 降到 ~25s,
            5 阶段 chat 从 200-250s 降到 ~130s;llm_bridge 自带 backoff 兜底限流)
        """
        n = len(members)
        # 收集每个 member 实际用的 model_id;None / 空 → 跟随 audioclaw 全局,视为同一池
        models = set()
        for mb in meta.members:
            if mb.is_moderator:
                continue
            models.add(mb.model_override or '__inherit__')
        diversity = len(models)
        if diversity >= 3:
            return (min(8, n), 0.3)
        # v1.6.0: 单/双模型 + agents ≥ 6 → 适度提并发,llm_bridge 自带 429/400015 退避兜底
        if n >= 6:
            return (3, 0.5)
        # 单/双模型 + agents < 6 → 近串行 + 大错峰,牺牲速度换可用性
        return (2, 0.8)

    # ---- classify ----

    def _handle_classify(self, payload: dict) -> None:
        """让首席秘书决定:用户这条消息是 start_protocol(动用全员决策) 还是 direct_answer(首席秘书直答)?"""
        question = (payload or {}).get('question', '').strip()
        if not question:
            return
        meta = get_chat(self.chat_id)
        if not meta:
            return
        # 没有专家 → 首席秘书必须直答
        if not any(not m.is_moderator for m in meta.members):
            self._publish_moderator_msg('（群里没有专家，首席秘书直接回应）', kind='message')
            return

        endpoint = self._moderator_endpoint()
        members = self._resolve_members(meta)
        history = list_messages(self.chat_id)
        chat_state_hint = self._derive_chat_state_hint(history, meta)
        try:
            result = classify_user_message(
                endpoint=endpoint,
                user_info=self._user_info,
                members=members,
                initial_topic=meta.initial_topic,
                history=history,
                user_message=question,
                chat_state_hint=chat_state_hint,
            )
        except Exception as e:
            # 兜底:分类失败默认 direct_answer 让首席秘书直接回应,而不是误触发新一轮 protocol
            self._publish_error(f'classify 异常,退化到 direct_answer: {e}', traceback.format_exc())
            self._publish_moderator_msg('抱歉,我刚才出了点状况。能再说一遍你的意思吗?', kind='message')
            return

        if result.action == 'direct_answer':
            text = result.direct_answer_text or '(首席秘书选择直接回答但未给出文本)'
            self._publish_moderator_msg(text, kind='message')
            return
        # v2.1.0: classify 加 4 个元意图作为按钮的自然语言兜底
        if result.action == 'force_vote':
            self._publish_system_notice('收到自然语言"投票" — 触发开始投票...')
            self.request_vote()
            return
        if result.action == 'force_close':
            self._publish_system_notice('收到自然语言"采纳" — 触发当前讨论收口...')
            self.request_force_close()
            return
        if result.action == 'overturn':
            self._publish_system_notice('收到自然语言"推翻" — 推翻当前结论并重启讨论...')
            self.request_overturn()
            return
        if result.action == 'continue_debate':
            # 让讨论继续:如果在 awaiting_continue 状态,清掉 pending 并恢复
            if self._pending_continue_payload:
                payload = self._pending_continue_payload
                self._pending_continue_payload = None
                self._task_queue.put(('phase_debate', payload))
                self._publish_system_notice('继续自由讨论...')
            else:
                self._publish_moderator_msg('当前没在等待继续的位置 — 如果想讨论新议题请直说。', kind='message')
            return
        # v2.1.0 自由讨论模式: chitchat → 走 freestyle 调度器(不进流水线)
        if result.action == 'chitchat':
            if meta.discussion_kind == 'freestyle':
                self._task_queue.put(('freestyle_chitchat', {'question': question}))
                return
            else:
                # 协议模式下 LLM 给 chitchat 实际上等价于 direct_answer
                self._publish_moderator_msg('(收到闲聊消息,但当前是协议讨论模式;如果你想聊天可以在创建群时选自由讨论模式。)', kind='message')
                return
        # start_protocol → 进流水线
        # v2.1.0 自由讨论模式: start_protocol 时按 freestyle_fallback_mode 降级到协议风格
        if meta.discussion_kind == 'freestyle':
            fallback = meta.freestyle_fallback_mode or 'quick'
            self._publish_system_notice(
                f'识别到任务需求,从自由讨论切到协议讨论({fallback})模式跑完决策流程...'
            )
            # 临时把当前 chat 的 discussion_mode 改成 fallback,跑完后恢复原 freestyle
            # 实际上 chat.discussion_mode 在 phase_debate 处使用;这里直接 swap 一次即可
            meta.discussion_mode = fallback if fallback in ('quick', 'discuss', 'roast') else 'quick'
            update_chat(meta)
        self._task_queue.put(('phase_proposal', {'question': question}))
        self._discussion_calls += 1  # 首席秘书自己的分类调用算一次

    def _derive_chat_state_hint(self, history, meta) -> str:
        """给 classify 提供 chat 当前状态的简短描述,让 LLM 在判定元动作时有上下文。"""
        # v2.1.0: 把 chat 顶层模式作为最高优先级 hint — LLM 据此选 chitchat / direct_answer / start_protocol
        kind = getattr(meta, 'discussion_kind', 'protocol')
        kind_prefix = ''
        if kind == 'freestyle':
            kind_prefix = (
                '【chat 顶层模式: 自由讨论 (freestyle)】\n'
                '本群是闲聊/拟人对话场景,**不在跑决策协议**。\n'
                '- 用户消息是日常聊天/分享/感想/观点交流/轻量推荐/问"怎么看"或"该不该"但没有要求交付物 → 选 `chitchat`(让群里 agent 平等发言)\n'
                '- 用户消息明确要求输出方案/文档/代码/计划/评估结论/可执行交付物 → 选 `start_protocol`(切到协议讨论)\n'
                '- 用户问首席秘书简单问题/请你代答 → 选 `direct_answer`\n'
                '**注意:freestyle 模式下"聊聊/怎么看/推荐下/我有点焦虑/该不该"默认是 chitchat**,除非用户明确要"给我一套方案/完整分析/落地计划/代码/文档"。\n'
                'direct_answer 只在用户明确"@首席秘书"或要求你代答时用。\n\n'
            )
        else:
            kind_prefix = '【chat 顶层模式: 协议讨论 (protocol)】\n本群在跑决策流程,chitchat 一般不用(选 direct_answer 或对应元意图)。\n\n'

        if not history:
            return kind_prefix + '聊天刚创建,还没有任何讨论。'
        has_final = bool(getattr(meta, 'final_summary', ''))
        has_analysis = any(m.kind == 'analysis_panel' for m in history)
        has_debate = any(m.kind == 'debate_utterance' for m in history)
        has_proposal = any(m.kind in ('proposal_panel', 'consolidated_panel') for m in history)
        last = history[-1] if history else None
        awaiting_continue = (last and last.kind == 'message' and last.role == 'moderator'
                             and '未收口' in (last.text or ''))
        if has_final:
            return kind_prefix + '当前已有 final_summary(决策已收口),用户消息可能是:接受、推翻、追问、新议题。'
        if awaiting_continue:
            return kind_prefix + '自由讨论已 N 条但还没收口,首席秘书刚问用户"继续 / 投票"。用户的回复大概率是 continue_debate 或 force_vote。'
        if has_debate:
            return kind_prefix + '当前在 phase_debate(自由讨论/互怼)阶段,专家正在辩论;还没投票。'
        if has_analysis:
            return kind_prefix + '交叉分析已完成,正在进入辩论或投票阶段。'
        if has_proposal:
            return kind_prefix + '专家已抛方案,正在 review/分析阶段。'
        return kind_prefix + '议题刚开始,流水线还没启动。'

    # ---- phase 1: proposal ----

    def _handle_phase_proposal(self, payload: dict) -> None:
        question = (payload or {}).get('question', '').strip()
        meta = get_chat(self.chat_id)
        if not question or not meta:
            return
        members = self._resolve_silent_members(meta)
        if not members:
            return
        self._publish_system_notice(
            f'阶段 1/4 — 抛方案：{len(members)} 位专家正在独立产出方案（彼此不看）...'
        )

        # 完成一个就立即 publish,不等批 — 用户能错峰看到每个 agent 的产出
        def _emit_proposal(p):
            if p.error:
                return
            text = (
                f'方案概要：{p.summary}\n'
                f'关键选择：{p.key_choices}\n'
                f'为什么这么做：{p.rationale}'
            )
            agent_msg = ChatMessage(
                id='', chat_id=self.chat_id, role='agent',
                sender_id=p.agent_id, sender_name=p.agent_name,
                mentioned=[], text=text, mode='chat',
                kind='proposal', timestamp=time.time(),
                extra=p.to_dict(),
            )
            saved = append_message(self.chat_id, agent_msg)
            self._publish_message_event(saved, finalized=True)

        mw, stagger = self._safe_concurrency(meta, members)
        proposals = run_proposal_round(
            question=question, members=members,
            timeout_per_agent=30, max_workers=mw,
            submit_stagger_s=stagger,
            on_each=_emit_proposal,
        )

        # v2.1.0 R4: 如果 proposal 阶段全员失败(LLM/网络/限流全挂) 不发 proposal_panel
        # 否则前端看到一个"propose 阶段完成"的 panel 但内容都是 [未响应],下游 review/analysis
        # 也会跳过 valid_proposer_ids=0 → 流水线静默死掉
        # 改为发 system_notice 错误并停止流水线,等用户介入(发"继续/重试"会走 _try_resume_after_error)
        valid_proposers = [p for p in proposals if not p.error and (p.summary or '') not in ('', '(未给出)')]
        if not valid_proposers:
            err_count = sum(1 for p in proposals if p.error)
            self._publish_system_notice(
                f'⚠️ 后台错误：方案阶段全员失败({err_count}/{len(proposals)} agent 未响应,'
                f'可能是 LLM 网络中断/限流/积分不足)。流水线已暂停,网络恢复后回复"**继续**"或"**重试**"重新跑方案阶段。'
            )
            return

        # v2.1.0 P1: 同质化检测 + 差异化补轮
        # 跑完第一轮后,让首席秘书评估这 N 份方案是否高度同质化(都奔同一商业模式/产品形态)。
        # 同质化分 ≥ 60 → 触发"差异化补轮":让 agent 看完第一轮所有方案后补一个被忽略的视角。
        # 第二轮 sealed parallel 跑(看不到别人写第二份内容),只看到第一轮 listing。
        # 两轮合并后一起喂 consolidate,主流方案仍保留,光谱扩展。
        if len(valid_proposers) >= 5:  # < 5 个方案就没必要补轮(本身就少)
            try:
                secretary_ep = self._moderator_endpoint()
                summaries = [p.summary for p in valid_proposers]
                homo_score, trigger_second = assess_propose_homogeneity(
                    endpoint=secretary_ep,
                    question=question,
                    summaries=summaries,
                )
                if trigger_second:
                    self._publish_system_notice(
                        f'阶段 1.5/4 — 第一轮方案同质化较高(评估分 {homo_score}/100),'
                        f'触发"差异化补轮":让各专家看完前 {len(valid_proposers)} 份方案后,'
                        f'补一个被忽略的角度(约 30-60s)...'
                    )
                    # 只让"在第一轮有效产出"的 agent 跑第二轮(失败的不再叫)
                    second_members = [m for m in members
                                      if m[0].id in {p.agent_id for p in valid_proposers}]
                    second_props = run_second_propose_round(
                        question=question, first_round=proposals,
                        members=second_members,
                        timeout_per_agent=30, max_workers=mw,
                        submit_stagger_s=stagger,
                        on_each=_emit_proposal,
                    )
                    # 过滤"跳过差异化补轮"和 error
                    extra_valid = [
                        p for p in second_props
                        if not p.error and p.summary and '跳过差异化补轮' not in p.summary
                    ]
                    if extra_valid:
                        proposals = proposals + extra_valid
                        self._publish_system_notice(
                            f'差异化补轮完成,新增 {len(extra_valid)} 份不同视角方案,'
                            f'合计 {len(valid_proposers) + len(extra_valid)} 份进入合并阶段。'
                        )
                    else:
                        self._publish_system_notice(
                            f'差异化补轮全员选择跳过(确实没找到不同角度),按第一轮方案进入合并。'
                        )
            except Exception as e:
                # 同质化检测 / 补轮失败,不影响主流程
                self._publish_system_notice(f'差异化补轮跳过(评估失败:{str(e)[:60]})')

        # 阶段汇总(panel)
        panel_text = self._render_proposal_panel(proposals)
        panel_msg = ChatMessage(
            id='', chat_id=self.chat_id, role='moderator',
            sender_id=MODERATOR_ID, sender_name=get_moderator_name(),
            mentioned=[], text=panel_text, kind='proposal_panel',
            timestamp=time.time(),
            extra={'proposals': [p.to_dict() for p in proposals]},
        )
        saved = append_message(self.chat_id, panel_msg)
        self._publish_message_event(saved, finalized=True)
        self._discussion_calls += sum(1 for p in proposals if not p.error)

        # 进入阶段 1.5：合并同源方案
        self._task_queue.put(('phase_consolidate', {
            'question': question,
            'proposals': [p.to_dict() for p in proposals],
        }))

    # ---- phase 1.5: consolidate（合并同源方案）----

    def _handle_phase_consolidate(self, payload: dict) -> None:
        """首席秘书单次调用,识别同源方案 → 合并成 K 个共识方案。失败兜底为不合并(每个 raw 方案各自成 cid)。"""
        question = (payload or {}).get('question', '').strip()
        proposals = [_proposal_from_dict(d) for d in (payload or {}).get('proposals') or []]
        meta = get_chat(self.chat_id)
        if not question or not meta or not proposals:
            return
        valid_proposals = [p for p in proposals if not p.error]
        # v2.1.1 Bug #3: valid proposal 太少不值得跑下游(consolidate 本身的产出会很烂)
        # 之前: not valid_proposals → return (太严苛,基本不触发)
        # 现在: valid 数 < 2 → 暂停 + 发明确通知,等用户回"继续"
        if len(valid_proposals) < 2:
            err_count = sum(1 for p in proposals if p.error)
            self._publish_system_notice(
                f'⚠️ 后台错误：方案阶段只有 {len(valid_proposals)} 个有效方案({err_count}/{len(proposals)} agent 未响应),'
                f'不足以做"合并同源"。流水线已暂停,网络恢复后回复"**继续**"或"**重试**"重跑方案阶段。'
            )
            return

        self._publish_system_notice('阶段 2/5 — 首席秘书正在识别同源方案,合并出共识方案集...')

        try:
            mod_endpoint = self._moderator_endpoint()
            result = run_consolidate_round(
                question=question, proposals=proposals,
                moderator_endpoint=mod_endpoint,
                moderator_name=get_moderator_name(),
                timeout=60,
            )
            if result.error:
                # v2.1.1 Bug #3: consolidate 失败时 — 如果是断网/LLM 错误(network/urlopen)则暂停而非 fallback
                err_text = str(result.error).lower()
                if any(kw in err_text for kw in ('urlopen', 'errno', 'unreachable', 'timeout',
                                                  'connectionerror', 'getaddrinfo')):
                    self._publish_system_notice(
                        f'⚠️ 后台错误：合并阶段 LLM 调用失败({result.error[:120]})。'
                        f'流水线已暂停,网络恢复后回复"**继续**"或"**重试**",系统会从合并阶段续跑。'
                    )
                    return
                # 非网络类失败 → 旧的 fallback 行为(LLM 输出格式错等)
                self._publish_system_notice(
                    f'⚠️ 首席秘书合并失败({result.error}),系统兜底:每个原始方案各自独立。'
                )
                result = consolidation_fallback(proposals)
        except Exception as e:
            err_text = str(e).lower()
            if any(kw in err_text for kw in ('urlopen', 'errno', 'unreachable', 'timeout',
                                              'connectionerror', 'getaddrinfo')):
                self._publish_system_notice(
                    f'⚠️ 后台错误：合并阶段网络异常({str(e)[:120]})。回复"继续"重试。'
                )
                return
            self._publish_error(f'consolidate 异常,fallback 不合并: {e}', traceback.format_exc())
            result = consolidation_fallback(proposals)

        # 首席秘书发布"共识方案"汇总气泡
        panel_text = self._render_consolidated_panel(result)
        panel_msg = ChatMessage(
            id='', chat_id=self.chat_id, role='moderator',
            sender_id=MODERATOR_ID, sender_name=get_moderator_name(),
            mentioned=[], text=panel_text, kind='consolidated_panel',
            timestamp=time.time(),
            extra={
                'consolidated': [c.to_dict() for c in result.consolidated],
                'merge_reasoning': result.merge_reasoning,
            },
        )
        saved = append_message(self.chat_id, panel_msg)
        self._publish_message_event(saved, finalized=True)
        self._discussion_calls += 1

        # 如果合并后只剩 1 个 cid（全员共识）→ 跳过 vote 直接进 summary
        # v2.1.0 Bug[24]: 创意议题(命名/文案/代码) 即使共识方向唯一也不能跳,
        #                  否则每 agent 列的具体候选(产物)会被一句概要揉压丢失;
        #                  改为照常走 review/analysis 让 agent 评每个候选主推/次推/改进点
        if len(result.consolidated) <= 1:
            if _has_creative_outputs(proposals, question):
                self._publish_system_notice(
                    f'合并后共识方向只剩 1 个,但议题包含具体产物清单(命名/文案/代码),'
                    f'继续走审查 → 分析 → 投票流程让专家评估每个候选。'
                )
                self._task_queue.put(('phase_review', {
                    'question': question,
                    'proposals': [p.to_dict() for p in proposals],
                    'consolidated': [c.to_dict() for c in result.consolidated],
                }))
                return
            self._publish_system_notice(
                f'共识方案合并后只剩 1 个方向,系统跳过分析/投票,直接进最终判断。'
            )
            self._task_queue.put(('phase_summary', {
                'question': question,
                'proposals': [p.to_dict() for p in proposals],
                'consolidated': [c.to_dict() for c in result.consolidated],
                'analyses': [],
                'votes': [],
                'tally': {result.consolidated[0].cid: len(valid_proposals)} if result.consolidated else {},
                'unanimous': True,
            }))
            return

        # 进入阶段 2.5: agent 审查合并(可能触发 v2 修订)
        self._task_queue.put(('phase_review', {
            'question': question,
            'proposals': [p.to_dict() for p in proposals],
            'consolidated': [c.to_dict() for c in result.consolidated],
        }))

    # ---- phase 2.5: agent 并发审查首席秘书的合并 ----

    def _handle_phase_review(self, payload: dict) -> None:
        question = (payload or {}).get('question', '').strip()
        proposals = [_proposal_from_dict(d) for d in (payload or {}).get('proposals') or []]
        consolidated = [_consolidated_from_dict(d) for d in (payload or {}).get('consolidated') or []]
        meta = get_chat(self.chat_id)
        if not question or not meta or not consolidated:
            return
        members = self._resolve_silent_members(meta)
        # 链式 filter:proposal 阶段失败的 agent(没有自己的方案) — 让他参与 review 也没基础,
        # 只会泛泛说"我同意合并",对决策无信息量,后续也会缺席,先排除掉
        # v2.1.0 R2: 中途加入的 agent(joined_at > 上一次 proposal_panel timestamp)虽然没参与
        # propose,但应该放行参与 review/后续阶段。sealed_rounds builder 内部检测 own_prop 是
        # None 时切到"中途加入观察者"prompt 段。
        valid_proposer_ids = {p.agent_id for p in proposals if not p.error and p.summary and p.summary != '(未给出)'}
        late_join_ids = self._collect_late_join_ids(meta)
        if valid_proposer_ids:
            members = [m for m in members if m[0].id in valid_proposer_ids or m[0].id in late_join_ids]
        if not members:
            return
        late_count = sum(1 for m in members if m[0].id in late_join_ids)
        late_suffix = f', 含 {late_count} 位中途加入' if late_count > 0 else ''
        self._publish_system_notice(
            f'阶段 2.5/5 — 各专家审查首席秘书的合并方案 ({len(members)} 位独立审查{late_suffix},彼此不看)...'
        )

        def _emit_review(r):
            if r.error:
                return
            text = ('✓ 接受合并：' + r.review_text) if r.accept else ('✕ 异议：' + r.review_text)
            agent_msg = ChatMessage(
                id='', chat_id=self.chat_id, role='agent',
                sender_id=r.agent_id, sender_name=r.agent_name,
                mentioned=[], text=text, mode='chat',
                kind='review', timestamp=time.time(),
                extra=r.to_dict(),
            )
            saved = append_message(self.chat_id, agent_msg)
            self._publish_message_event(saved, finalized=True)

        mw, stagger = self._safe_concurrency(meta, members)
        reviews = run_merge_review_round(
            question=question, consolidated=consolidated, members=members,
            timeout_per_agent=30, max_workers=mw,
            submit_stagger_s=stagger,
            on_each=_emit_review,
        )

        # v2.1.1 Bug #3: review 阶段全员失败 → 暂停而非空走 panel + 继续 analysis
        valid_reviews = [r for r in reviews if not r.error]
        if reviews and not valid_reviews:
            err_count = sum(1 for r in reviews if r.error)
            self._publish_system_notice(
                f'⚠️ 后台错误：审查阶段全员失败({err_count}/{len(reviews)} agent 未响应,'
                f'可能是 LLM 网络中断/限流)。流水线已暂停,网络恢复后回复"**继续**"或"**重试**"重跑审查阶段。'
            )
            return

        # 汇总 panel
        panel_text = self._render_review_panel(reviews)
        panel_msg = ChatMessage(
            id='', chat_id=self.chat_id, role='moderator',
            sender_id=MODERATOR_ID, sender_name=get_moderator_name(),
            mentioned=[], text=panel_text, kind='merge_review_panel',
            timestamp=time.time(),
            extra={
                'reviews': [r.to_dict() for r in reviews],
                'objection_count': sum(1 for r in reviews if not r.accept and not r.error),
            },
        )
        saved = append_message(self.chat_id, panel_msg)
        self._publish_message_event(saved, finalized=True)
        self._discussion_calls += sum(1 for r in reviews if not r.error)

        has_objection = any(not r.accept for r in reviews if not r.error)

        if has_objection:
            # 有异议 → 触发 v2 修订
            self._task_queue.put(('phase_consolidate_v2', {
                'question': question,
                'proposals': [p.to_dict() for p in proposals],
                'v1_consolidated': [c.to_dict() for c in consolidated],
                'reviews': [r.to_dict() for r in reviews],
            }))
        else:
            # 全员接受 → 直接进 analysis (用 v1 consolidated)
            self._publish_system_notice('全员接受首席秘书的合并 → 直接进入交叉分析阶段')
            self._task_queue.put(('phase_analysis', {
                'question': question,
                'proposals': [p.to_dict() for p in proposals],
                'consolidated': [c.to_dict() for c in consolidated],
            }))

    # ---- phase 2.7: 首席秘书基于异议修订合并(只在有异议时跑) ----

    def _handle_phase_consolidate_v2(self, payload: dict) -> None:
        question = (payload or {}).get('question', '').strip()
        proposals = [_proposal_from_dict(d) for d in (payload or {}).get('proposals') or []]
        v1_consolidated = [_consolidated_from_dict(d) for d in (payload or {}).get('v1_consolidated') or []]
        reviews = [_review_from_dict(d) for d in (payload or {}).get('reviews') or []]
        meta = get_chat(self.chat_id)
        if not question or not meta or not v1_consolidated:
            return

        objection_count = sum(1 for r in reviews if not r.accept and not r.error)
        self._publish_system_notice(
            f'阶段 2.7/5 — 首席秘书综合 {objection_count} 条异议,修订合并方案...'
        )

        valid_proposers = [p.agent_name for p in proposals if not p.error]
        try:
            mod_endpoint = self._moderator_endpoint()
            result = run_consolidate_v2_round(
                question=question,
                v1_consolidated=v1_consolidated,
                reviews=reviews,
                valid_proposer_names=valid_proposers,
                proposals=proposals,
                moderator_endpoint=mod_endpoint,
                moderator_name=get_moderator_name(),
                timeout=60,
            )
            if result.error:
                self._publish_system_notice(
                    f'⚠️ 首席秘书v2 修订失败({result.error}),保持 v1 合并继续。'
                )
                # fallback: v1 不变,直接进 analysis
                self._task_queue.put(('phase_analysis', {
                    'question': question,
                    'proposals': [p.to_dict() for p in proposals],
                    'consolidated': [c.to_dict() for c in v1_consolidated],
                }))
                return
        except Exception as e:
            self._publish_error(f'consolidate_v2 异常: {e}', traceback.format_exc())
            self._task_queue.put(('phase_analysis', {
                'question': question,
                'proposals': [p.to_dict() for p in proposals],
                'consolidated': [c.to_dict() for c in v1_consolidated],
            }))
            return

        # 修订后的 consolidated_panel (revision='revised')
        panel_text = self._render_consolidated_panel(result)
        panel_msg = ChatMessage(
            id='', chat_id=self.chat_id, role='moderator',
            sender_id=MODERATOR_ID, sender_name=get_moderator_name(),
            mentioned=[], text=panel_text, kind='consolidated_panel',
            timestamp=time.time(),
            extra={
                'consolidated': [c.to_dict() for c in result.consolidated],
                'merge_reasoning': result.merge_reasoning,
                'revision': 'revised',
                'review_decisions': result.review_decisions,
            },
        )
        saved = append_message(self.chat_id, panel_msg)
        self._publish_message_event(saved, finalized=True)
        self._discussion_calls += 1

        # 1 个 cid 全员共识 → 跳过 analysis/vote 直接 summary
        # v2.1.0 Bug[24]: 创意议题继续走 analysis,让 agent 对单一共识下的多个具体候选评主推/次推/改进点
        if len(result.consolidated) <= 1:
            if _has_creative_outputs(proposals, question):
                self._publish_system_notice(
                    '修订后共识方向只剩 1 个,但议题包含具体产物清单,继续走交叉分析让专家评每个候选。'
                )
                self._task_queue.put(('phase_analysis', {
                    'question': question,
                    'proposals': [p.to_dict() for p in proposals],
                    'consolidated': [c.to_dict() for c in result.consolidated],
                }))
                return
            self._publish_system_notice('修订后只剩 1 个共识方案,跳过分析/投票直接出最终判断。')
            self._task_queue.put(('phase_summary', {
                'question': question,
                'proposals': [p.to_dict() for p in proposals],
                'consolidated': [c.to_dict() for c in result.consolidated],
                'analyses': [], 'votes': [],
                'tally': ({result.consolidated[0].cid: len(valid_proposers)}
                          if result.consolidated else {}),
                'unanimous': True,
            }))
            return

        # 进 analysis (用 v2 consolidated)
        self._task_queue.put(('phase_analysis', {
            'question': question,
            'proposals': [p.to_dict() for p in proposals],
            'consolidated': [c.to_dict() for c in result.consolidated],
        }))

    # ---- phase 2: cross analysis ----

    def _handle_phase_analysis(self, payload: dict) -> None:
        question = (payload or {}).get('question', '').strip()
        proposals = [_proposal_from_dict(d) for d in (payload or {}).get('proposals') or []]
        consolidated = [_consolidated_from_dict(d) for d in (payload or {}).get('consolidated') or []]
        meta = get_chat(self.chat_id)
        if not question or not meta or not consolidated:
            return
        members = self._resolve_silent_members(meta)
        # 链式 filter:只保留 proposal 阶段产出过 valid 方案的 agent(承袭 review 阶段约束)
        # v2.1.0 R2: 中途加入者也放行(走 sealed_rounds 内部"中途加入观察者"prompt)
        valid_proposer_ids = {p.agent_id for p in proposals if not p.error and p.summary and p.summary != '(未给出)'}
        late_join_ids = self._collect_late_join_ids(meta)
        if valid_proposer_ids:
            members = [m for m in members if m[0].id in valid_proposer_ids or m[0].id in late_join_ids]
        if not members:
            return
        self._publish_system_notice(
            f'阶段 3/5 — 交叉分析：{len(members)} 位专家独立评估 {len(consolidated)} 个共识方案的优劣（彼此不看）...'
        )

        def _emit_analysis(a):
            if a.error:
                return
            text_lines = [f'偏好：{a.preferred_cid} ({a.preferred_label})',
                          f'偏好理由：{a.preferred_reason}']
            if a.evaluations:
                text_lines.append('客观评价：')
                for ev in a.evaluations:
                    pros = ' / '.join(ev.pros) if ev.pros else '(无)'
                    cons = ' / '.join(ev.cons) if ev.cons else '(无)'
                    text_lines.append(f'- {ev.cid}: 优势={pros} | 劣势={cons}')
            agent_msg = ChatMessage(
                id='', chat_id=self.chat_id, role='agent',
                sender_id=a.agent_id, sender_name=a.agent_name,
                mentioned=[], text='\n'.join(text_lines), mode='chat',
                kind='analysis', timestamp=time.time(),
                extra=a.to_dict(),
            )
            saved = append_message(self.chat_id, agent_msg)
            self._publish_message_event(saved, finalized=True)

        mw, stagger = self._safe_concurrency(meta, members)
        analyses = run_cross_analysis_round(
            question=question, consolidated=consolidated, members=members,
            timeout_per_agent=45, max_workers=mw,
            submit_stagger_s=stagger,
            on_each=_emit_analysis,
        )

        # v2.1.1 Bug #3: analysis 阶段全员失败 → 暂停而非空走 panel + 进 vote(必空)
        valid_analyses = [a for a in analyses if not a.error]
        if analyses and not valid_analyses:
            err_count = sum(1 for a in analyses if a.error)
            self._publish_system_notice(
                f'⚠️ 后台错误：分析阶段全员失败({err_count}/{len(analyses)} agent 未响应,'
                f'可能是 LLM 网络中断/限流)。流水线已暂停,网络恢复后回复"**继续**"或"**重试**"重跑分析阶段。'
            )
            return

        panel_text = self._render_analysis_panel(analyses, consolidated)
        panel_msg = ChatMessage(
            id='', chat_id=self.chat_id, role='moderator',
            sender_id=MODERATOR_ID, sender_name=get_moderator_name(),
            mentioned=[], text=panel_text, kind='analysis_panel',
            timestamp=time.time(),
            extra={
                'analyses': [a.to_dict() for a in analyses],
                'consolidated': [c.to_dict() for c in consolidated],
            },
        )
        saved = append_message(self.chat_id, panel_msg)
        self._publish_message_event(saved, finalized=True)
        self._discussion_calls += sum(1 for a in analyses if not a.error)

        # v1.6.1 三模式路由:
        #   quick   → 直接 vote
        #   discuss → 有分歧时 phase_debate(和谐讨论);全员一致跳过
        #   roast   → 即使全员一致也进入一轮红队压力测试,符合用户选择"互怼"的模式预期
        valid_analyses = [a for a in analyses if not a.error and a.preferred_cid]
        unique_prefs = {a.preferred_cid for a in valid_analyses}
        mode = getattr(meta, 'discussion_mode', 'quick')
        force_roast_pressure_test = mode == 'roast' and len(valid_analyses) > 0 and len(unique_prefs) <= 1
        wants_debate = (
            (mode == 'discuss' and len(unique_prefs) > 1)
            or (mode == 'roast' and len(valid_analyses) > 0)
        )

        if wants_debate:
            if force_roast_pressure_test:
                self._publish_system_notice('🔥 互怼模式下全员偏好一致 — 仍进入红队压力测试,专门挑共识方案的硬伤。')
            self._task_queue.put(('phase_debate', {
                'question': question,
                'proposals': [p.to_dict() for p in proposals],
                'consolidated': [c.to_dict() for c in consolidated],
                'analyses': [a.to_dict() for a in analyses],
                'discussion_mode': mode,
                'force_roast_pressure_test': force_roast_pressure_test,
            }))
        else:
            if mode in ('discuss', 'roast') and len(unique_prefs) <= 1:
                self._publish_system_notice('全员偏好一致 → 跳过讨论,直接进投票')
            self._task_queue.put(('phase_vote', {
                'question': question,
                'proposals': [p.to_dict() for p in proposals],
                'consolidated': [c.to_dict() for c in consolidated],
                'analyses': [a.to_dict() for a in analyses],
                'debate_utterances': [],
            }))

    # ---- phase 3.5: 互怼辩论(事件驱动,debate_enabled 时跑) ----

    def _handle_phase_debate(self, payload: dict) -> None:
        question = (payload or {}).get('question', '').strip()
        proposals = [_proposal_from_dict(d) for d in (payload or {}).get('proposals') or []]
        consolidated = [_consolidated_from_dict(d) for d in (payload or {}).get('consolidated') or []]
        analyses = [_analysis_from_dict(d) for d in (payload or {}).get('analyses') or []]
        meta = get_chat(self.chat_id)
        if not question or not meta or not consolidated:
            return
        members = self._resolve_silent_members(meta)
        # 关键过滤:防"幽灵 agent" — 只有在 analysis 阶段产出了有效偏好的 agent,
        # 才允许参与 debate/stance/vote。如果前面阶段因网关限流失败,这个 agent
        # 不应该突然在 debate 里冒出来主导讨论(用户看到非常诡异)。
        valid_agent_ids = {a.agent_id for a in analyses if not a.error and a.preferred_cid}
        if valid_agent_ids:
            members = [m for m in members if m[0].id in valid_agent_ids]
        if not members:
            return
        # 讨论模式:discuss(和谐研讨) / roast(激烈互怼)
        mode = (payload or {}).get('discussion_mode') or getattr(meta, 'discussion_mode', 'discuss')
        if mode not in ('discuss', 'roast'):
            mode = 'discuss'
        force_roast_pressure_test = bool((payload or {}).get('force_roast_pressure_test'))

        def _emit_debate(u: DebateUtterance):
            if u.error:
                return
            cid_chip = f' [支持 {u.supports_cid}]' if u.supports_cid else ''
            text = u.text + cid_chip
            agent_msg = ChatMessage(
                id='', chat_id=self.chat_id, role='agent',
                sender_id=u.agent_id, sender_name=u.agent_name,
                mentioned=[], text=text, mode='chat',
                kind='debate_utterance', timestamp=time.time(),
                extra=u.to_dict(),
            )
            saved = append_message(self.chat_id, agent_msg)
            self._publish_message_event(saved, finalized=True)

        # 拿到本会话已经发过的 debate utterances(用户可能选"继续"再来一轮)
        prior_debate = [_debate_from_dict(d) for d in (payload or {}).get('prior_debate_utterances') or []]
        is_continuation = bool(prior_debate)

        if is_continuation:
            self._publish_system_notice(f'用户选择继续,在 {len(prior_debate)} 条已有发言基础上继续...')
        elif mode == 'roast':
            self._publish_system_notice('🔥 互怼模式 — 一场谁也不服谁的辩论,挑刺、反击,直到对方服输...')
        else:
            self._publish_system_notice('💬 研讨模式 — agent 自由发言,可能融合多个方案的优点...')

        all_utterances: List[DebateUtterance] = list(prior_debate)
        new_utterances: List[DebateUtterance] = []

        # 每次进 phase_debate 给的名额(不减 prior_debate)。
        # 用户回"继续"后会再次进来 → 再分配同样的名额,这是用户主动选择的体感:
        # 想聊就再聊一轮。绝对硬上限只用大数防失控死循环。
        # roast 模式更激烈,容许更多发言;discuss 模式更克制。
        UTTERANCE_LIMIT_PER_ENTRY = 30 if mode == 'roast' else 20
        ABSOLUTE_HARD_CAP = 100 if mode == 'roast' else 80

        if len(prior_debate) >= ABSOLUTE_HARD_CAP:
            self._publish_system_notice(
                f'讨论已累计 {len(prior_debate)} 条(达到绝对上限 {ABSOLUTE_HARD_CAP}),'
                f'强制进入投票。'
            )
            self._task_queue.put(('phase_vote', {
                'question': question,
                'proposals': [p.to_dict() for p in proposals],
                'consolidated': [c.to_dict() for c in consolidated],
                'analyses': [a.to_dict() for a in analyses],
                'debate_utterances': [u.to_dict() for u in all_utterances],
            }))
            return

        try:
            new_utterances = run_debate_dynamic(
                question=question,
                consolidated=consolidated,
                analyses=analyses,
                members=members,
                prior_utterances=prior_debate,
                mode=mode,
                force_pressure_test=force_roast_pressure_test,
                timeout_per_agent=45,
                inter_message_delay=(1.0, 2.0),
                max_utterances=UTTERANCE_LIMIT_PER_ENTRY,
                max_queries=UTTERANCE_LIMIT_PER_ENTRY * 3,
                consecutive_pass_limit=3,
                on_each=_emit_debate,
            )
            all_utterances.extend(new_utterances)
            self._discussion_calls += sum(1 for u in new_utterances if not u.error)
        except Exception as e:
            self._publish_error(f'debate 异常,跳过自由讨论直接投票: {e}', traceback.format_exc())

        # 关键:只看"本次新发"是否达到 20。本次没达到 = 自然结束(连续 PASS),进投票。
        # 这样避免"prior=20,本次=0 但 total>=20"的死循环。
        spoke_new = len([u for u in new_utterances if not u.error])
        spoke_total = len([u for u in all_utterances if not u.error])
        if spoke_new >= UTTERANCE_LIMIT_PER_ENTRY:
            # 首席秘书发一条带上下文的提示,保存到 meta 等用户回复
            meta_obj = get_chat(self.chat_id)
            if meta_obj is not None:
                payload_dump = {
                    'question': question,
                    'proposals': [p.to_dict() for p in proposals],
                    'consolidated': [c.to_dict() for c in consolidated],
                    'analyses': [a.to_dict() for a in analyses],
                    'debate_utterances': [u.to_dict() for u in all_utterances],
                    'force_roast_pressure_test': force_roast_pressure_test,
                }
                self._pending_continue_payload = payload_dump
            tip = (
                f'💬 自由讨论已进行 {spoke_total} 条但仍未收口。'
                f'回复"**继续**"再讨论一轮;或回复其他内容直接进入投票。'
            )
            self._publish_moderator_msg(tip, kind='message')
            self._publish_event(ChatEvent(
                type='chat_state', chat_id=self.chat_id,
                payload={'state': 'awaiting_user_continue_or_vote'},
            ))
            return  # 等用户输入,不进 vote
        else:
            if spoke_total == 0:
                self._publish_system_notice('讨论无人发言 — 全员认同分析阶段的客观判断,直接进入投票。')
            else:
                self._publish_system_notice(f'讨论自然结束(共 {spoke_total} 条发言)。')

        # v2.1.0 方案 B: 自然收口 → 只对"实际在 debate 发过言"的 agent 跑 stance,
        # stance 末尾 [支持 C#] 即等价投票, 转 Vote(origin='stance') 作为预计算票。
        # 没参与 debate 的 agent 在 phase_vote 走 silent vote(origin='silent')。
        # 这样消除 stance + vote 的内容重复,同时保留 silent 投票对非参与者的独立性。
        precomputed_votes: List[Vote] = []
        if spoke_total > 0:
            speaker_ids = {u.agent_id for u in all_utterances if not u.error and u.agent_id}
            stance_members = [m for m in members if m[0].id in speaker_ids]
            if stance_members:
                stance_utterances = self._run_stance_announcement(
                    question, consolidated, analyses, all_utterances, stance_members,
                )
                # stance_utterances 由 _run_stance_announcement 返回的是 debate + 新 stance 拼接,
                # 实际新 stance 是后半段; 这里直接抽 supports_cid 转 Vote
                new_stance = [u for u in stance_utterances if u not in all_utterances]
                precomputed_votes = _stance_to_votes(new_stance, consolidated)
                all_utterances = stance_utterances

        self._task_queue.put(('phase_vote', {
            'question': question,
            'proposals': [p.to_dict() for p in proposals],
            'consolidated': [c.to_dict() for c in consolidated],
            'analyses': [a.to_dict() for a in analyses],
            'debate_utterances': [u.to_dict() for u in all_utterances],
            'precomputed_votes': [v.to_dict() for v in precomputed_votes],
        }))

    def _handle_phase_stance_then_vote(self, payload: dict) -> None:
        """用户在 20/30 条上限后选投票(强制截断)走这条。

        v2.1.0 方案 B: 强制截断不是"自然收口仪式",不再跑 stance,直接全员 silent vote。
        (自然收口的 stance→vote 路径已在 _handle_phase_debate 内闭环处理。)
        """
        self._publish_system_notice('收到投票指令,跳过收口仪式,全员独立投票...')
        # payload 已含 question/proposals/consolidated/analyses/debate_utterances,
        # 直接转发给 phase_vote,不带 precomputed_votes → phase_vote 全员 silent
        self._task_queue.put(('phase_vote', payload))

    def _run_stance_announcement(self, question, consolidated, analyses,
                                   debate_utterances, members):
        """讨论结束后跑一轮 stance announcement,返回追加 stance 后的全部 utterances。"""
        self._publish_system_notice('🎙 各专家正在向首席秘书表态最终立场...')

        def _emit_stance(u: DebateUtterance):
            if u.error:
                return
            cid_chip = f' [支持 {u.supports_cid}]' if u.supports_cid else ''
            # 末尾标签如果 LLM 自己已经写过就不重复加
            text = u.text if u.supports_cid and f'[支持 {u.supports_cid}]' in u.text else (u.text + cid_chip)
            agent_msg = ChatMessage(
                id='', chat_id=self.chat_id, role='agent',
                sender_id=u.agent_id, sender_name=u.agent_name,
                mentioned=[MODERATOR_ID], text=text, mode='chat',
                kind='debate_utterance', timestamp=time.time(),
                extra={**u.to_dict(), 'is_stance_announcement': True},
            )
            saved = append_message(self.chat_id, agent_msg)
            self._publish_message_event(saved, finalized=True)

        meta_for_concurrency = get_chat(self.chat_id)
        mw, stagger = self._safe_concurrency(meta_for_concurrency, members) if meta_for_concurrency else (min(8, len(members)), 0.4)
        try:
            stances = run_stance_announcement_round(
                question=question,
                consolidated=consolidated,
                analyses=analyses,
                debate_utterances=debate_utterances,
                members=members,
                moderator_name=get_moderator_name(),
                timeout_per_agent=30,
                max_workers=mw,
                submit_stagger_s=stagger,
                on_each=_emit_stance,
            )
            self._discussion_calls += sum(1 for u in stances if not u.error)
            return list(debate_utterances) + list(stances)
        except Exception as e:
            self._publish_error(f'stance_announcement 异常: {e}', traceback.format_exc())
            return debate_utterances

    # ---- phase 3: silent vote ----

    def _handle_phase_vote(self, payload: dict) -> None:
        question = (payload or {}).get('question', '').strip()
        proposals = [_proposal_from_dict(d) for d in (payload or {}).get('proposals') or []]
        consolidated = [_consolidated_from_dict(d) for d in (payload or {}).get('consolidated') or []]
        analyses = [_analysis_from_dict(d) for d in (payload or {}).get('analyses') or []]
        # v1.6.1 从 debate 阶段过来时会带辩论历史;直接来(debate_enabled=False)时为空
        debate_utterances = [_debate_from_dict(d) for d in (payload or {}).get('debate_utterances') or []]
        # v2.1.0: 自然收口路径会带 precomputed_votes (参与辩论者从 stance 转的票)
        precomputed_votes: List[Vote] = [_vote_from_dict(d) for d in (payload or {}).get('precomputed_votes') or []]
        meta = get_chat(self.chat_id)
        if not question or not meta or not consolidated:
            return
        members = self._resolve_silent_members(meta)
        # 同 phase_debate:filter 到完成 analysis 的子集,防幽灵 agent 投票
        valid_agent_ids = {a.agent_id for a in analyses if not a.error and a.preferred_cid}
        if valid_agent_ids:
            members = [m for m in members if m[0].id in valid_agent_ids]
        if not members:
            return

        # v2.1.0 方案 B: 已通过 stance 表态的 agent 跳过 silent vote,只对剩下的跑独立投
        already_voted_ids = {v.agent_id for v in precomputed_votes if v.agent_id}
        members_to_vote = [m for m in members if m[0].id not in already_voted_ids]

        if precomputed_votes and members_to_vote:
            self._publish_system_notice(
                f'阶段 4/5 — {len(precomputed_votes)} 位经辩论已表态,'
                f'另 {len(members_to_vote)} 位未参与辩论者独立投票...'
            )
        elif precomputed_votes:
            self._publish_system_notice(
                f'阶段 4/5 — {len(precomputed_votes)} 位经辩论已完成表态,无需补投。'
            )
        else:
            self._publish_system_notice(
                f'阶段 4/5 — 沉默投票：{len(members)} 位专家正在独立投票 {len(consolidated)} 个共识方案（看不到彼此的票）...'
            )

        def _emit_vote(v):
            if v.error:
                return
            change_note = f' （从初始倾向改变：{v.change_basis}）' if v.changed_from_analysis else ''
            text = f'投票：{v.voted_for_cid} ({v.voted_for_label})\n理由：{v.reason}{change_note}'
            agent_msg = ChatMessage(
                id='', chat_id=self.chat_id, role='agent',
                sender_id=v.agent_id, sender_name=v.agent_name,
                mentioned=[], text=text, mode='chat',
                kind='vote_ballot', timestamp=time.time(),
                extra=v.to_dict(),
            )
            saved = append_message(self.chat_id, agent_msg)
            self._publish_message_event(saved, finalized=True)

        silent_votes: List[Vote] = []
        if members_to_vote:
            mw, stagger = self._safe_concurrency(meta, members_to_vote)
            # vote 在 debate 之后跑,网关已经预热,即使多模型也加大错峰避免投票失败
            if debate_utterances:
                stagger = max(stagger, 0.6)
            silent_votes = run_silent_vote_round(
                question=question, consolidated=consolidated, analyses=analyses,
                members=members_to_vote,
                debate_utterances=debate_utterances,
                timeout_per_agent=30, max_workers=mw,
                submit_stagger_s=stagger,
                on_each=_emit_vote,
            )

        # 合并: stance 转的票 + silent 投的票
        votes: List[Vote] = list(precomputed_votes) + list(silent_votes)
        tally = tally_votes(votes, consolidated)

        # v2.1.0 P6: 投票阶段全员失败 → 暂停流水线,不发 vote_panel,**不进 phase_summary**。
        # 等网络恢复 + 用户回复"继续/重试" 走 _try_resume_after_error,内部识别"无 vote_panel
        # 但有 analysis_panel" 状态 → 重跑 phase_vote (而非降级为 phase_summary)。
        # 这样用户拿到的最终结果仍是有"完整投票数据"的 final,不是 preferred 兜底版。
        valid_votes = [v for v in votes if not v.error and (v.voted_for_cid or '').strip()]
        if votes and not valid_votes:
            err_count = sum(1 for v in votes if v.error)
            self._publish_system_notice(
                f'⚠️ 后台错误：投票阶段全员失败({err_count}/{len(votes)} agent 未响应,'
                f'可能是 LLM 网络中断/限流/积分不足)。流水线已暂停,网络恢复后回复'
                f'"**继续**"或"**重试**",系统会重新跑投票阶段。'
            )
            return

        origin_summary = _vote_origin_summary(votes)
        panel_text = self._render_vote_panel(votes, tally, consolidated)
        panel_msg = ChatMessage(
            id='', chat_id=self.chat_id, role='moderator',
            sender_id=MODERATOR_ID, sender_name=get_moderator_name(),
            mentioned=[], text=panel_text, kind='vote_panel',
            timestamp=time.time(),
            extra={
                'votes': [v.to_dict() for v in votes],
                'tally': tally,
                'consolidated': [c.to_dict() for c in consolidated],
                'origin_summary': origin_summary,
            },
        )
        saved = append_message(self.chat_id, panel_msg)
        self._publish_message_event(saved, finalized=True)
        self._discussion_calls += sum(1 for v in votes if not v.error)

        # 进入阶段 5
        self._task_queue.put(('phase_summary', {
            'question': question,
            'proposals': [p.to_dict() for p in proposals],
            'consolidated': [c.to_dict() for c in consolidated],
            'analyses': [a.to_dict() for a in analyses],
            'votes': [v.to_dict() for v in votes],
            'tally': tally,
            'origin_summary': origin_summary,
            'debate_utterances': [u.to_dict() for u in debate_utterances],
        }))

    # ---- phase 4: 首席秘书唱票 + 高阶判断 + @用户 ----

    def _handle_phase_summary(self, payload: dict) -> None:
        question = (payload or {}).get('question', '').strip()
        proposals = [_proposal_from_dict(d) for d in (payload or {}).get('proposals') or []]
        consolidated = [_consolidated_from_dict(d) for d in (payload or {}).get('consolidated') or []]
        analyses = [_analysis_from_dict(d) for d in (payload or {}).get('analyses') or []]
        votes = [_vote_from_dict(d) for d in (payload or {}).get('votes') or []]
        tally = (payload or {}).get('tally') or {}
        origin_summary = (payload or {}).get('origin_summary') or _vote_origin_summary(votes)
        unanimous = bool((payload or {}).get('unanimous', False))
        debate_utterances = [_debate_from_dict(d) for d in (payload or {}).get('debate_utterances') or []]
        meta = get_chat(self.chat_id)
        if not meta:
            return
        members = self._resolve_members(meta)
        endpoint = self._moderator_endpoint()
        self._publish_system_notice(
            '阶段 5/5 — 首席秘书正在做唱票 + 高阶判断 + @用户...'
            + (' （全员共识,无需投票）' if unanimous else '')
        )
        try:
            summary_text = generate_final_summary(
                endpoint=endpoint, user_info=self._user_info,
                members=members, initial_topic=meta.initial_topic,
                user_question=question,
                proposals=proposals, consolidated=consolidated,
                analyses=analyses, votes=votes,
                tally=tally, unanimous=unanimous,
                debate_utterances=debate_utterances,
            )
        except Exception as e:
            self._publish_error(f'final_summary 失败: {e}', traceback.format_exc())
            return

        # 直接落库为 final_summary,前端按既有 final_summary 渲染。
        # vote_round 作为用户可见轮次,用于推翻/重跑后区分历史结论和当前结论。
        final_round = int(getattr(meta, 'vote_round', 0) or 0) + 1
        msg = ChatMessage(
            id='', chat_id=self.chat_id, role='moderator',
            sender_id=MODERATOR_ID, sender_name=get_moderator_name(),
            mentioned=['user'], text=summary_text,
            kind='final_summary', timestamp=time.time(),
            extra={
                'vote_round': final_round,
                'is_current': True,
                'vote_origin_summary': origin_summary,
            },
        )
        saved = append_message(self.chat_id, msg)
        # 同步存到 meta.final_summary,旧的"采纳/推翻"按钮可继续使用
        meta.final_summary = summary_text
        meta.vote_round = final_round
        meta.status = 'active'
        update_chat(meta)
        self._publish_message_event(saved, finalized=True)
        self._publish_event(ChatEvent(
            type='chat_state', chat_id=self.chat_id,
            payload={'state': 'awaiting_user_after_vote', 'final_summary': summary_text},
        ))
        self._discussion_calls += 1

    # ---- direct relay (用户 @ 单个专家的旁路) ----

    # v2.1.0 自由讨论模式 chitchat handler
    # 流程: LLM 决定哪 1-3 个 agent 该发言 → 各 agent 串行短发言(可互相 @)
    # 节流: 同一 agent 60s 内不重复被调度选中(用户主动 @ 不受限,见 relay 路径)
    _FREESTYLE_AGENT_COOLDOWN_S = 60
    # 单话题软上限(首席秘书自然过渡)
    _FREESTYLE_SOFT_LIMIT = 15
    _FREESTYLE_MID_LIMIT = 30
    _FREESTYLE_HARD_LIMIT = 50
    _FREESTYLE_AUTO_ROUNDS = 3

    def _handle_freestyle_chitchat(self, payload: dict) -> None:
        """自由讨论模式下处理用户闲聊消息:
        1) 选 1-3 个 agent (基于消息内容 + 角色契合 + 冷却)
        2) 串行让他们发言(每条短发言,允许互相 @)
        3) 检测上限 → 首席秘书自然过渡
        """
        question = (payload or {}).get('question', '').strip()
        round_num = int((payload or {}).get('round_num') or 0)
        meta = get_chat(self.chat_id)
        if not question or not meta:
            return
        members = [m for m in meta.members if not m.is_moderator]
        if not members:
            self._publish_moderator_msg('(群里没有专家,无人接话)', kind='message')
            return

        # 1) 统计当前话题已经发了多少条 agent 消息(粗略:近 30 分钟内 agent 消息数)
        msgs = list_messages(self.chat_id)
        recent_threshold = time.time() - 30 * 60
        recent_agent_msgs = [m for m in msgs
                             if m.timestamp > recent_threshold
                             and m.role == 'agent' and m.kind in ('message', 'freestyle_utterance')]
        recent_count = len(recent_agent_msgs)

        # 2) 上限检测
        if recent_count >= self._FREESTYLE_HARD_LIMIT:
            self._publish_moderator_msg(
                f'(本话题已聊了 {recent_count} 条,我建议起个新话题,或者切到任务模式说说你想做什么。)',
                kind='message',
            )
            return

        # 3) 选 1-3 个 agent(基于消息内容 + 角色契合 + 冷却)
        cooldown_ids = self._freestyle_cooldown_agents(msgs)
        candidates = [m for m in members if m.agent_id not in cooldown_ids]
        if not candidates:
            # 全员冷却了 → 放松冷却
            candidates = members

        # 用 LLM 选择 — 节省调用,简单方案先用关键词 + 冷却
        # TODO 优化: 加 LLM 判断"谁最该回应这条消息"
        import random as _random
        if round_num == 0:
            n_speakers = min(3, len(candidates))
        else:
            n_speakers = min(2, len(candidates))
        chosen = _random.sample(candidates, n_speakers)

        # 4) 串行发言
        resolved = self._resolve_members(meta)
        agent_map = {a.id: a for a in resolved}
        style_hint = self._freestyle_style_hint(meta)
        # v2.1.1 Bug fix: submit_user_message 已 set _user_just_spoke,这里 task 已被消费
        # 应清掉,否则后面所有 agent 调度立即 break 一条消息都发不出来
        self._user_just_spoke.clear()
        spoke_now = 0
        for cm in chosen:
            if self._user_just_spoke.is_set():
                break  # 用户又说话了(新消息),中止当前批次让新 classify 接手
            ag = agent_map.get(cm.agent_id)
            if not ag:
                continue
            if self._stream_freestyle_response(ag, meta, question, style_hint):
                spoke_now += 1

        # 5) 软上限提示
        after_count = recent_count + spoke_now
        if (
            spoke_now > 0
            and not self._user_just_spoke.is_set()
            and after_count < self._FREESTYLE_SOFT_LIMIT
            and round_num + 1 < self._FREESTYLE_AUTO_ROUNDS
        ):
            self._task_queue.put(('freestyle_chitchat', {
                'question': question,
                'round_num': round_num + 1,
            }))
            return

        if after_count >= self._FREESTYLE_SOFT_LIMIT and recent_count < self._FREESTYLE_MID_LIMIT:
            self._publish_moderator_msg(
                f'(话题挺有意思,目前已 {after_count} 条 — '
                f'要继续聊还是换个角度? 你说一句我们再展开。)',
                kind='message',
            )
        elif after_count >= self._FREESTYLE_MID_LIMIT:
            self._publish_moderator_msg(
                f'(话题已聊了 {after_count} 条 — 要继续还是起个新方向? '
                f'如果有具体任务,我可以切到任务模式跑全流程。)',
                kind='message',
            )

    def _freestyle_cooldown_agents(self, msgs) -> set:
        """找出处于冷却中的 agent_id(60 秒内已经被自动调度发过言)。"""
        now = time.time()
        out = set()
        cutoff = now - self._FREESTYLE_AGENT_COOLDOWN_S
        for m in reversed(msgs[-30:]):
            if m.timestamp < cutoff:
                break
            if m.role == 'agent' and m.kind in ('message', 'freestyle_utterance'):
                out.add(m.sender_id)
        return out

    def _freestyle_style_hint(self, meta) -> str:
        """根据 chat 的 freestyle_style 给 agent 加发言基调提示。"""
        style = (meta.freestyle_style or '').strip()
        if not style:
            return ''
        # 内置预设
        preset_hints = {
            'serious': '严肃 / 克制 / 有理有据,引用论据',
            'casual': '轻松 / 贴近生活 / 口语化',
            'humor': '诙谐 / 抖机灵 / 调侃 / 玩梗',
            'healing': '温和 / 共情 / 不评判 / 偶尔抒情',
            'brainstorm': '跳跃 / 互相激发 / 敢说怪点子',
            'argumentative': '杠精 / 来回挑刺 / 爱抬杠',
            'academic': '引理 / 归谬 / 辩论流程感',
        }
        hint = preset_hints.get(style, style)  # 不在预设里 = 用户自定义文本
        return f'# 发言基调\n{hint}\n'

    def _stream_freestyle_response(self, ag, meta, user_msg, style_hint):
        """让单个 agent 以 freestyle 风格发言。短一些,允许 @ 别人或用户。"""
        teammates = [a for a in self._resolve_members(meta) if a.id != ag.id]
        sys = (
            f'你是 {ag.name}。\n\n'
            f'【你的人设】\n{ag.soul_md or ag.identity_md or "(无)"}\n\n'
            f'【当前情景】\n'
            f'你在一个自由讨论群聊里(非任务/非决策),群里有 {len(teammates)+1} 位专家 + '
            f'首席秘书 + 用户。这是闲聊场景,不是 5 阶段决策协议。\n\n'
            f'{style_hint}\n'
            f'【发言纪律】\n'
            f'- 短发言(1-3 句话),口语化\n'
            f'- 不要给"分析框架/方法论"\n'
            f'- 不要总结别人的话\n'
            f'- 可以 @ 别人(`@<name>`)接龙,但每条最多 @ 1 人\n'
            f'- 如果对话题没共鸣或没新观点,可以说"我先听听"或者简短附和\n'
            f'- 尽量接住最近一位专家的话,让对话像群聊一样自然往前走\n'
            f'- **不要写超过 100 字**\n'
        )
        from .llm_bridge import LlmMessage
        endpoint = self._resolve_endpoint_for(ag, meta)
        if not endpoint:
            return
        # 拼 history(只取近 8 条做上下文)
        history = list_messages(self.chat_id)[-8:]
        hist_lines = []
        for m in history:
            who = m.sender_name or m.sender_id or '?'
            hist_lines.append(f'[{who}] {(m.text or "")[:120]}')
        msgs = [
            LlmMessage('system', sys),
            LlmMessage('user',
                f'群聊近 8 条:\n' + '\n'.join(hist_lines) +
                f'\n\n用户刚说: {user_msg}\n\n请用 1-3 句话发言。'),
        ]
        try:
            text = ''
            from .llm_bridge import call_llm_stream
            for chunk in call_llm_stream(endpoint, msgs, timeout=20):
                if self._user_just_spoke.is_set():
                    break
                text += chunk
            text = text.strip()
            if not text:
                return
            agent_msg = ChatMessage(
                id='', chat_id=self.chat_id, role='agent',
                sender_id=ag.id, sender_name=ag.name,
                text=text, kind='freestyle_utterance', timestamp=time.time(),
            )
            saved = append_message(self.chat_id, agent_msg)
            self._publish_message_event(saved, finalized=True)
            return True
        except Exception as e:
            self._publish_error(f'freestyle 调用 {ag.name} 失败: {e}', '')
        return False

    def _resolve_endpoint_for(self, ag, meta):
        """根据 agent + chat member 的 model_override 拿对应 endpoint。"""
        # 复用现有 endpoint 解析逻辑(查 chat_session 已有方法)
        members = self._resolve_members(meta)
        endpoints = self._resolve_silent_members(meta)
        for a, ep, _role in endpoints:
            if a.id == ag.id:
                return ep
        return None

    def _handle_relay(self, payload: dict) -> None:
        agent_id = (payload or {}).get('agent_id', '')
        question = (payload or {}).get('question', '').strip()
        meta = get_chat(self.chat_id)
        if not meta or not agent_id or not question:
            return
        ag = next((a for a in self._resolve_members(meta) if a.id == agent_id), None)
        if ag is None:
            self._publish_system_notice(f'目标 agent {agent_id} 不在群里,无法 relay')
            return
        # 复用 _stream_agent_response 跑一次该 agent
        from .moderator import ModeratorDecision  # 类型提示用
        decision = ModeratorDecision(
            action='route', mode='chat',
            next_speaker=ag.id, speaker_name=ag.name,
            instruction=question, say_to_user='', reason='direct relay', raw='',
        )
        self._stream_agent_response(ag, decision, self._resolve_members(meta), meta)

    # ---- 阶段 panel 渲染（markdown 文本，extra 里有结构化数据备前端用）----

    def _render_proposal_panel(self, proposals: List[Proposal]) -> str:
        lines = ['💡 **阶段 1：抛方案** — 各专家独立产出（无相互锚定）', '']
        for p in proposals:
            head = f'**{p.agent_name}**'
            if p.role:
                from .discussion_roles import get_role
                r = get_role(p.role)
                if r:
                    head += f' {r.badge}'
            if p.error:
                lines.append(f'{head}：[未响应] {p.error}')
                lines.append('')
                continue
            lines.append(head)
            lines.append(f'- 方案概要：{p.summary}')
            lines.append(f'- 关键选择：{p.key_choices}')
            lines.append(f'- 为什么：{p.rationale}')
            lines.append('')
        return '\n'.join(lines).rstrip()

    def _render_consolidated_panel(self, result: ConsolidationResult) -> str:
        rev_tag = '（v2 — 已根据 agent 异议修订）' if result.revision == 'revised' else '（v1 — 初次合并,等待审查）'
        lines = [f'🧩 **阶段 2：合并同源方案** {rev_tag}', '']
        if result.merge_reasoning:
            lines.append(f'_首席秘书合并思路:_ {result.merge_reasoning}')
            lines.append('')
        for c in result.consolidated:
            lines.append(f'**{c.cid}** — {c.concept}')
            lines.append(f'- 关键选择: {c.key_choices}')
            lines.append(f'- 理由: {c.rationale}')
            lines.append(f'- 跟其他方向的差异: {c.distinctive_axis}')
            merged = '、'.join(c.merged_proposer_names) or '(无)'
            lines.append(f'- 涵盖原始方案: {merged}')
            lines.append('')
        # v2 时附带异议处理情况
        if result.revision == 'revised' and result.review_decisions:
            lines.append('---')
            lines.append('_首席秘书对各 agent 异议的处理:_')
            for rd in result.review_decisions:
                name = rd.get('agent_name', '')
                decision = rd.get('decision', '')
                expl = rd.get('explanation', '')
                lines.append(f'- **{name}**: {decision} — {expl}')
        return '\n'.join(lines).rstrip()

    def _render_review_panel(self, reviews: List[MergeReview]) -> str:
        accept_count = sum(1 for r in reviews if r.accept and not r.error)
        objection_count = sum(1 for r in reviews if not r.accept and not r.error)
        lines = [
            f'📋 **阶段 2.5：合并审查** — '
            f'{accept_count} 位接受 / {objection_count} 位提出异议',
            ''
        ]
        for r in reviews:
            head = f'**{r.agent_name}**'
            if r.role:
                from .discussion_roles import get_role
                role = get_role(r.role)
                if role:
                    head += f' {role.badge}'
            if r.error:
                lines.append(f'{head}：[未响应] {r.error}')
                continue
            tag = '✓ 接受' if r.accept else '✕ 异议'
            lines.append(f'{head} {tag}')
            lines.append(f'  {r.review_text}')
            lines.append('')
        return '\n'.join(lines).rstrip()

    def _render_analysis_panel(self, analyses: List[CrossAnalysis],
                                consolidated: List[ConsolidatedProposal]) -> str:
        cid_to_concept = {c.cid: c.concept for c in consolidated}
        lines = ['🔬 **阶段 3：交叉分析** — 各专家独立评估每个共识方案的优劣', '']
        for a in analyses:
            head = f'**{a.agent_name}**'
            if a.role:
                from .discussion_roles import get_role
                r = get_role(a.role)
                if r:
                    head += f' {r.badge}'
            if a.error:
                lines.append(f'{head}：[未响应] {a.error}')
                lines.append('')
                continue
            lines.append(head)
            pref_label = cid_to_concept.get(a.preferred_cid, a.preferred_label)
            lines.append(f'- 偏好 → **{a.preferred_cid}** ({pref_label})：{a.preferred_reason}')
            for ev in a.evaluations:
                pros = ' / '.join(ev.pros) if ev.pros else '(无)'
                cons = ' / '.join(ev.cons) if ev.cons else '(无)'
                lines.append(f'  - {ev.cid}: 优 [{pros}] / 劣 [{cons}]')
            lines.append('')
        return '\n'.join(lines).rstrip()

    def _render_vote_panel(self, votes: List[Vote], tally: Dict[str, int],
                            consolidated: List[ConsolidatedProposal]) -> str:
        cid_to_concept = {c.cid: c.concept for c in consolidated}
        lines = ['🗳️ **阶段 4：沉默投票** — 各专家独立投票共识方案（看不到彼此）', '']
        origin_summary = _vote_origin_summary(votes)
        if origin_summary['stance_count']:
            lines.append(
                f"注：本轮 {origin_summary['stance_count']} 票来自讨论收尾表态，"
                f"{origin_summary['silent_count']} 票来自后续独立投票。"
            )
            lines.append('')
        if tally:
            sorted_tally = sorted(tally.items(), key=lambda kv: -kv[1])
            lines.append('**票数分布**：')
            for cid, count in sorted_tally:
                concept = cid_to_concept.get(cid, '')
                lines.append(f'- **{cid}** ({concept}): {count} 票')
            lines.append('')
        lines.append('**每位投票详情**：')
        for v in votes:
            if v.error:
                lines.append(f'- **{v.agent_name}**：[未响应]')
                continue
            change_tag = ' ⟳ 改变倾向' if v.changed_from_analysis else ''
            origin_tag = '（讨论表态折算）' if getattr(v, 'origin', '') == 'stance' else ''
            label = cid_to_concept.get(v.voted_for_cid, v.voted_for_label)
            lines.append(f'- **{v.agent_name}** → **{v.voted_for_cid}** ({label}){change_tag}{origin_tag}：{v.reason}')
            if v.changed_from_analysis and v.change_basis:
                lines.append(f'    依据：{v.change_basis}')
        return '\n'.join(lines)

    # 已删除：_handle_silent_round（v1.2 沉默轮）— v1.3 phase_proposal 取代之。
    # 需要回看历史实现：git checkout v1.2.0


    # 已删除：_schedule_next_turn（v1.0-1.2 首席秘书-as-dispatcher 调度）— v1.3 由
    # _handle_classify + 5 个 phase handler 取代之。需要回看：git checkout v1.2.0

    def _resolve_members(self, meta: ChatMeta) -> List[AgentInstance]:
        agents = []
        for m in meta.members:
            if m.agent_id == MODERATOR_ID:
                continue
            a = next((x for x in self._all_agents if x.id == m.agent_id), None)
            if a:
                agents.append(a)
        return agents

    # 已删除：_handle_route（v1.0-1.2 首席秘书-as-dispatcher 单 agent 串行 routing）— v1.3 直接
    # 用 _stream_agent_response 通过 _handle_relay 完成"用户 @ 单专家"的旁路。

    def _stream_agent_response(self, agent: AgentInstance, decision, members: List[AgentInstance], meta: ChatMeta) -> None:
        try:
            # 专家 agent 走该成员自己设置的 model_override；execute 模式不受影响
            # （host_caller 里 execute 走 openclaw CLI 是另一条 pipeline，统一用 senseaudio-vl）
            endpoint = self._expert_endpoint(agent.id, meta)
            history_messages = list_messages(self.chat_id)
            llm_history = self._build_agent_llm_context(agent, history_messages, members, meta, decision)

            placeholder_msg = ChatMessage(
                id=uuid.uuid4().hex[:16],
                chat_id=self.chat_id, role='agent',
                sender_id=agent.id, sender_name=agent.name,
                mentioned=[],
                text='',
                mode=decision.mode,
                kind='message',
                timestamp=time.time(),
            )
            self._publish_message_event(placeholder_msg, finalized=False)

            collected = []
            interrupted = False
            for tok in stream_agent_turn(
                agent=agent,
                history_messages=llm_history,
                mode=decision.mode,
                endpoint=endpoint,
                chat_message_for_execute=decision.instruction,
            ):
                # 用户插话或强制取消 → 立即收尾
                if self._user_just_spoke.is_set() or self._cancel_current.is_set():
                    interrupted = True
                    break
                collected.append(tok)
                self._publish_chunk(placeholder_msg.id, tok)
            text = ''.join(collected).strip()
            if not text:
                text = '(无输出)'
            if interrupted:
                text = text + '\n\n（已被用户打断）'
            placeholder_msg.text = text
            placeholder_msg.timestamp = time.time()
            # 持久化
            saved = append_message(self.chat_id, placeholder_msg)
            placeholder_msg.id = saved.id  # 持久化后的 id
            # finalize
            self._publish_message_event(placeholder_msg, finalized=True)
            # 计数
            if getattr(decision, 'mode', 'chat') == 'chat':
                self._discussion_calls += 1
            # 被用户打断 → 不再走预设流程，让"用户刚说话"的 classify 任务接手
            if interrupted:
                self._cancel_current.clear()
                # _user_just_spoke 由 submit_user_message / pause 自动触发，不在这里清
                return
            # v1.3：_stream_agent_response 只在 _handle_relay 路径被调,relay 是用户 @ 单专家的
            # 一次性回应,不再 auto-schedule 下一轮(有需要用户会再发消息)。
        except Exception as e:
            self._failures_per_agent[agent.id] = self._failures_per_agent.get(agent.id, 0) + 1
            self._publish_error(f'agent {agent.name} 失败: {e}', traceback.format_exc())
            if self._failures_per_agent[agent.id] >= EXECUTE_MAX_FAILURES_PER_AGENT:
                self._publish_moderator_msg(
                    f'@{self._user_info.nickname} agent {agent.name} 已连续失败 '
                    f'{self._failures_per_agent[agent.id]} 次，请决定是否踢出或暂停。',
                    kind='message', mentioned=['user'],
                )

    def _build_agent_llm_context(self, agent: AgentInstance, history: List[ChatMessage],
                                 members: List[AgentInstance], meta: ChatMeta, decision) -> List[LlmMessage]:
        # 找该 agent 的 discussion_role,传给 prompt builder 注入对抗 prompt 块
        mb = next((m for m in meta.members if m.agent_id == agent.id), None)
        role_tag = mb.discussion_role if mb else None
        sys_prompt = build_agent_chat_system_prompt(
            agent=agent,
            user_info=self._user_info,
            teammates=members,
            initial_topic=meta.initial_topic,
            discussion_role=role_tag,
        )
        msgs: List[LlmMessage] = [LlmMessage('system', sys_prompt)]
        # 把 history 中的对话转成 user-role 上下文（以"群聊速记"形式）
        chat_log_lines = []
        for m in history:
            if m.kind == 'final_summary':
                continue
            speaker = m.sender_name
            mention_part = f' → @{",".join(m.mentioned)}' if m.mentioned else ''
            chat_log_lines.append(f'[{speaker}{mention_part}] {m.text}')
        chat_log = '\n'.join(chat_log_lines) if chat_log_lines else '（暂无历史）'
        msgs.append(LlmMessage('user', f'## 群聊记录\n{chat_log}\n\n## 首席秘书对你的指令\n{decision.instruction or "请发表你的观点"}'))
        return msgs

    # 已删除：_handle_vote_request 和 _handle_final_summary（v1.0-1.2 串行投票 + 首席秘书-as-dispatcher
    # 出汇总）— v1.3 phase_vote 改成 sealed parallel + phase_summary 直接落 ChatMessage。

    # ---- 发布事件 ----

    def _publish_event(self, event: ChatEvent) -> None:
        self.bus.publish(event)

    def _publish_message_event(self, msg: ChatMessage, finalized: bool) -> None:
        self._publish_event(ChatEvent(
            type='message_end' if finalized else 'message_start',
            chat_id=self.chat_id,
            payload={'message': self._msg_to_dict(msg)},
        ))

    def _publish_chunk(self, message_id: str, token: str) -> None:
        self._publish_event(ChatEvent(
            type='message_chunk',
            chat_id=self.chat_id,
            payload={'message_id': message_id, 'token': token},
        ))

    def _publish_moderator_msg(self, text: str, kind: str = 'message',
                               mentioned: Optional[List[str]] = None) -> ChatMessage:
        msg = ChatMessage(
            id='', chat_id=self.chat_id, role='moderator',
            sender_id=MODERATOR_ID, sender_name=get_moderator_name(),
            mentioned=mentioned or [],
            text=text, kind=kind,
            timestamp=time.time(),
        )
        msg = append_message(self.chat_id, msg)
        self._publish_message_event(msg, finalized=True)
        return msg

    def _publish_system_notice(self, text: str) -> None:
        msg = ChatMessage(
            id='', chat_id=self.chat_id, role='system',
            sender_id='system', sender_name='系统',
            text=text, kind='system_notice',
            timestamp=time.time(),
        )
        msg = append_message(self.chat_id, msg)
        self._publish_message_event(msg, finalized=True)

    def _publish_error(self, message: str, traceback_text: str = '') -> None:
        # 错误也作为 system_notice 持久化到聊天 → 用户能直接看到
        hint = ''
        if '401' in message or 'unauthorized' in message.lower() or '未登录' in message:
            hint = '\n→ 提示：AudioClaw 登录 token 可能已过期（24h 内有效），请重启 AudioClaw 让它刷新登录。'
        elif 'endpoint 未发现' in message or 'no endpoint' in message.lower():
            hint = '\n→ 提示：未找到可用 LLM。请确保 AudioClaw 在运行，或设置 SENSEAUDIO_API_KEY 环境变量。'
        elif 'JSON' in message or 'json' in message:
            hint = '\n→ 提示：首席秘书输出格式异常，下一轮会自动重试。'

        full_msg = f'⚠️ 后台错误：{message}{hint}'
        self._publish_system_notice(full_msg)
        # SSE error 事件供前端 toast（更显眼）
        self._publish_event(ChatEvent(
            type='error', chat_id=self.chat_id,
            payload={'message': message, 'traceback': traceback_text, 'hint': hint},
        ))

    @staticmethod
    def _msg_to_dict(msg: ChatMessage) -> dict:
        from dataclasses import asdict
        return asdict(msg)


# 已删除：_VoteBallotDecision（v1.0-1.2 串行投票时给 _stream_agent_response 的伪 decision 对象）
# v1.3 投票通过 sealed_rounds.run_silent_vote_round 直接并发,不需要这个 wrapper。

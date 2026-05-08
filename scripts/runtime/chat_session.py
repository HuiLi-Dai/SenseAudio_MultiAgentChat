"""群聊会话状态机：编排主C 决策 → agent 发言 → 投票 → 收口的完整循环。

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
from typing import Callable, Dict, List, Optional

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
)
from .repetition import RepetitionDetector
from .sealed_rounds import (
    Proposal, CrossAnalysis, Vote, ProposalEvaluation,
    ConsolidatedProposal, ConsolidationResult, MergeReview,
    run_proposal_round, run_cross_analysis_round, run_silent_vote_round,
    run_consolidate_round, consolidation_fallback,
    run_merge_review_round, run_consolidate_v2_round,
    tally_votes,
)
from .user_info import UserInfo, get_user_info


# 自我保护阈值
DISCUSSION_LIMIT = 20  # 讨论模式下累计 LLM 调用上限
EXECUTE_MAX_FAILURES_PER_AGENT = 2


def _proposal_from_dict(d: dict) -> Proposal:
    return Proposal(
        agent_id=d.get('agent_id', ''), agent_name=d.get('agent_name', ''),
        role=d.get('role'),
        summary=d.get('summary', ''),
        key_choices=d.get('key_choices', ''),
        rationale=d.get('rationale', ''),
        raw_text=d.get('raw_text', ''),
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
    )


def _consolidated_from_dict(d: dict) -> ConsolidatedProposal:
    return ConsolidatedProposal(
        cid=d.get('cid', ''),
        concept=d.get('concept', ''),
        key_choices=d.get('key_choices', ''),
        rationale=d.get('rationale', ''),
        merged_proposer_names=list(d.get('merged_proposer_names') or []),
        distinctive_axis=d.get('distinctive_axis', ''),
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
        # v1.3 决策协议:每条新用户消息都走 classify(主C 决定是否触发完整流水线),
        # 不需要 chat 级别的 silent_round_done 标志了。
        self._thread.start()

    # ---- 公共 API ----

    def submit_user_message(self, text: str, attachments: Optional[List[dict]] = None,
                            mention: Optional[str] = None) -> ChatMessage:
        """用户发送消息（在群里说话）。

        关键设计：用户的消息永远是最高优先级。
        1. 立即标记 _user_just_spoke → 正在 stream 的 agent 会提前收尾
        2. 清空 _task_queue 中残留的 schedule 任务（避免主C 沿旧路径继续）
        3. 如果群已收口/暂停，自动恢复 active
        4. 主C 立即被 schedule，且会在 prompt 里看到"用户刚说话了"的强提示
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

        # 给主C 强提示：用户刚说话，是最高优先级，必须先识别意图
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

        # —— v1.3 任务分发 ——
        # 1) 用户消息显式 @ 了单个非主C 的专家 → 走 relay,直接让那位专家回(旁路主C)
        # 2) 否则 → 走 classify,让主C 决定是 start_protocol(进 5 阶段) 还是 direct_answer
        #
        # 注：trigger 这个变量在 v1.3 没有用了(主C 不再做 dispatcher),保留只是为了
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

    def _detect_direct_relay_target(self, text: str, meta: Optional[ChatMeta]) -> Optional[str]:
        """如果用户消息显式 @ 了某一个**单个非主C 专家**,返回那个 agent_id;否则 None。

        多 @ / @所有人 / @主C / 没 @ → 都返回 None,走正常 classify。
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
        # v1.3：恢复 = 让主C 重新分类(看用户是不是要继续推进议题还是要换路径)
        self._task_queue.put(('classify', {'question': '用户刚恢复讨论。请基于历史上下文判断是否需要进入新一轮决策协议。'}))

    def cancel_current(self) -> None:
        """强制中断当前正在 stream 的 agent 输出。"""
        self._cancel_current.set()
        self._user_just_spoke.set()
        self._publish_system_notice('⏹️ 已请求中断当前轮次。')

    def request_vote(self) -> None:
        """用户主动按"开始投票"按钮。

        v1.3：投票内化在协议阶段 3,这个按钮的语义变成"立刻强制开启一轮新协议
        (跳过分类直接进抛方案)"。如果议题已经走完了流水线,这等于让大家再投一次。
        """
        meta = get_chat(self.chat_id)
        question = meta.initial_topic if meta else '用户请求重新发起一轮决策协议'
        self._task_queue.put(('phase_proposal', {'question': question}))

    def request_force_close(self) -> None:
        """用户主动按"采纳当前讨论"按钮,要求立即出最终汇总。

        v1.3：直接基于群里已有的 proposal/analysis/vote 历史走 phase_summary。
        如果历史里没有完整的流水线产物,phase_summary 会用空数据生成一个简短汇总。
        """
        meta = get_chat(self.chat_id)
        if not meta:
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
        meta = get_chat(self.chat_id)
        if meta and meta.final_summary:
            add_overturned_proposal(self.chat_id, {
                'recommended_plan': meta.final_summary,
                'vote_round': meta.vote_round,
            })
            meta.final_summary = ''
            meta.status = 'active'
            update_chat(meta)
        question = (meta.initial_topic if meta else '') + '\n\n（用户推翻了上一轮方案,请所有专家提出方向上明显不同于已推翻方案的新方案）'
        self._task_queue.put(('phase_proposal', {'question': question}))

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
        meta.members = [m for m in meta.members if m.agent_id != agent_id]
        update_chat(meta)
        notice = ChatMessage(
            id='', chat_id=self.chat_id, role='system',
            sender_id='system', sender_name='系统',
            text=f'已将 agent {agent_id} 移出群聊',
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
        agent = next((a for a in self._all_agents if a.id == agent_id), None)
        if agent is None:
            return False
        meta.members.append(ChatMember(
            agent_id=agent.id, name=agent.name,
            avatar_filename=agent.avatar_filename,
            model_override=model_override or None,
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
        # v1.5 协议:
        # classify → phase_proposal → phase_consolidate (v1) → phase_review →
        # phase_consolidate_v2 (only if 异议) → phase_analysis → phase_vote → phase_summary
        # relay 用于用户直接 @ 单个 agent 的旁路场景
        protocol_actions = {
            'classify', 'phase_proposal',
            'phase_consolidate', 'phase_review', 'phase_consolidate_v2',
            'phase_analysis', 'phase_vote', 'phase_summary', 'relay',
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
                'phase_vote': self._handle_phase_vote,
                'phase_summary': self._handle_phase_summary,
                'relay': self._handle_relay,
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
        """主C 调 LLM 用的 endpoint：base / api_key 跟全局共享，model 走首席秘书设置。"""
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
        过滤掉主C 和找不到 agent_loader 实例的成员。"""
        member_agents = self._resolve_members(meta)
        out = []
        for ag in member_agents:
            ep = self._expert_endpoint(ag.id, meta)
            mb = next((m for m in meta.members if m.agent_id == ag.id), None)
            role_tag = mb.discussion_role if mb else None
            out.append((ag, ep, role_tag))
        return out

    # ---- classify ----

    def _handle_classify(self, payload: dict) -> None:
        """让主C 决定:用户这条消息是 start_protocol(动用全员决策) 还是 direct_answer(主C 直答)?"""
        question = (payload or {}).get('question', '').strip()
        if not question:
            return
        meta = get_chat(self.chat_id)
        if not meta:
            return
        # 没有专家 → 主C 必须直答
        if not any(not m.is_moderator for m in meta.members):
            self._publish_moderator_msg('（群里没有专家，主C 直接回应）', kind='message')
            return

        endpoint = self._moderator_endpoint()
        members = self._resolve_members(meta)
        history = list_messages(self.chat_id)
        try:
            result = classify_user_message(
                endpoint=endpoint,
                user_info=self._user_info,
                members=members,
                initial_topic=meta.initial_topic,
                history=history,
                user_message=question,
            )
        except Exception as e:
            # 兜底：分类失败默认走 protocol（多视角好过缺席）
            self._publish_error(f'classify 异常,退化到 start_protocol: {e}', traceback.format_exc())
            self._task_queue.put(('phase_proposal', {'question': question}))
            return

        self._publish_thought(f'分类决策: {result.action}\n理由: {result.reason}')

        if result.action == 'direct_answer':
            text = result.direct_answer_text or '(主C 选择直接回答但未给出文本)'
            self._publish_moderator_msg(text, kind='message')
            return
        # start_protocol → 进流水线
        self._task_queue.put(('phase_proposal', {'question': question}))
        self._discussion_calls += 1  # 主C 自己的分类调用算一次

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
        proposals = run_proposal_round(
            question=question, members=members,
            timeout_per_agent=30, max_workers=min(8, len(members)),
        )
        # 各 agent 自己的提案作为单独 message 入库
        for p in proposals:
            if p.error:
                continue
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
        """主C 单次调用,识别同源方案 → 合并成 K 个共识方案。失败兜底为不合并(每个 raw 方案各自成 cid)。"""
        question = (payload or {}).get('question', '').strip()
        proposals = [_proposal_from_dict(d) for d in (payload or {}).get('proposals') or []]
        meta = get_chat(self.chat_id)
        if not question or not meta or not proposals:
            return
        valid_proposals = [p for p in proposals if not p.error]
        if not valid_proposals:
            return

        self._publish_system_notice('阶段 2/5 — 主C 正在识别同源方案,合并出共识方案集...')

        try:
            mod_endpoint = self._moderator_endpoint()
            result = run_consolidate_round(
                question=question, proposals=proposals,
                moderator_endpoint=mod_endpoint,
                moderator_name=get_moderator_name(),
                timeout=60,
            )
            if result.error:
                self._publish_system_notice(
                    f'⚠️ 主C 合并失败({result.error}),系统兜底:每个原始方案各自独立。'
                )
                result = consolidation_fallback(proposals)
        except Exception as e:
            self._publish_error(f'consolidate 异常,fallback 不合并: {e}', traceback.format_exc())
            result = consolidation_fallback(proposals)

        # 主C 发布"共识方案"汇总气泡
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
        if len(result.consolidated) <= 1:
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

    # ---- phase 2.5: agent 并发审查主C 的合并 ----

    def _handle_phase_review(self, payload: dict) -> None:
        question = (payload or {}).get('question', '').strip()
        proposals = [_proposal_from_dict(d) for d in (payload or {}).get('proposals') or []]
        consolidated = [_consolidated_from_dict(d) for d in (payload or {}).get('consolidated') or []]
        meta = get_chat(self.chat_id)
        if not question or not meta or not consolidated:
            return
        members = self._resolve_silent_members(meta)
        if not members:
            return
        self._publish_system_notice(
            f'阶段 2.5/5 — 各专家审查主C 的合并方案 ({len(members)} 位独立审查,彼此不看)...'
        )
        reviews = run_merge_review_round(
            question=question, consolidated=consolidated, members=members,
            timeout_per_agent=30, max_workers=min(8, len(members)),
        )
        # 单 agent review 入库
        for r in reviews:
            if r.error:
                continue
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
            self._publish_system_notice('全员接受主C 的合并 → 直接进入交叉分析阶段')
            self._task_queue.put(('phase_analysis', {
                'question': question,
                'proposals': [p.to_dict() for p in proposals],
                'consolidated': [c.to_dict() for c in consolidated],
            }))

    # ---- phase 2.7: 主C 基于异议修订合并(只在有异议时跑) ----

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
            f'阶段 2.7/5 — 主C 综合 {objection_count} 条异议,修订合并方案...'
        )

        valid_proposers = [p.agent_name for p in proposals if not p.error]
        try:
            mod_endpoint = self._moderator_endpoint()
            result = run_consolidate_v2_round(
                question=question,
                v1_consolidated=v1_consolidated,
                reviews=reviews,
                valid_proposer_names=valid_proposers,
                moderator_endpoint=mod_endpoint,
                moderator_name=get_moderator_name(),
                timeout=60,
            )
            if result.error:
                self._publish_system_notice(
                    f'⚠️ 主C v2 修订失败({result.error}),保持 v1 合并继续。'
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
        if len(result.consolidated) <= 1:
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
        if not members:
            return
        self._publish_system_notice(
            f'阶段 3/5 — 交叉分析：{len(members)} 位专家独立评估 {len(consolidated)} 个共识方案的优劣（彼此不看）...'
        )
        analyses = run_cross_analysis_round(
            question=question, consolidated=consolidated, members=members,
            timeout_per_agent=45, max_workers=min(8, len(members)),
        )
        # 单 agent 分析入库
        for a in analyses:
            if a.error:
                continue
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

        self._task_queue.put(('phase_vote', {
            'question': question,
            'proposals': [p.to_dict() for p in proposals],
            'consolidated': [c.to_dict() for c in consolidated],
            'analyses': [a.to_dict() for a in analyses],
        }))

    # ---- phase 3: silent vote ----

    def _handle_phase_vote(self, payload: dict) -> None:
        question = (payload or {}).get('question', '').strip()
        proposals = [_proposal_from_dict(d) for d in (payload or {}).get('proposals') or []]
        consolidated = [_consolidated_from_dict(d) for d in (payload or {}).get('consolidated') or []]
        analyses = [_analysis_from_dict(d) for d in (payload or {}).get('analyses') or []]
        meta = get_chat(self.chat_id)
        if not question or not meta or not consolidated:
            return
        members = self._resolve_silent_members(meta)
        if not members:
            return
        self._publish_system_notice(
            f'阶段 4/5 — 沉默投票：{len(members)} 位专家正在独立投票 {len(consolidated)} 个共识方案（看不到彼此的票）...'
        )
        votes = run_silent_vote_round(
            question=question, consolidated=consolidated, analyses=analyses,
            members=members,
            timeout_per_agent=30, max_workers=min(8, len(members)),
        )
        # 单 agent 投票入库
        for v in votes:
            if v.error:
                continue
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

        tally = tally_votes(votes, consolidated)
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
        }))

    # ---- phase 4: 主C 唱票 + 高阶判断 + @用户 ----

    def _handle_phase_summary(self, payload: dict) -> None:
        question = (payload or {}).get('question', '').strip()
        proposals = [_proposal_from_dict(d) for d in (payload or {}).get('proposals') or []]
        consolidated = [_consolidated_from_dict(d) for d in (payload or {}).get('consolidated') or []]
        analyses = [_analysis_from_dict(d) for d in (payload or {}).get('analyses') or []]
        votes = [_vote_from_dict(d) for d in (payload or {}).get('votes') or []]
        tally = (payload or {}).get('tally') or {}
        unanimous = bool((payload or {}).get('unanimous', False))
        meta = get_chat(self.chat_id)
        if not meta:
            return
        members = self._resolve_members(meta)
        endpoint = self._moderator_endpoint()
        self._publish_system_notice(
            '阶段 5/5 — 主C 正在做唱票 + 高阶判断 + @用户...'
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
            )
        except Exception as e:
            self._publish_error(f'final_summary 失败: {e}', traceback.format_exc())
            return

        # 直接落库为 final_summary,前端按既有 final_summary 渲染
        msg = ChatMessage(
            id='', chat_id=self.chat_id, role='moderator',
            sender_id=MODERATOR_ID, sender_name=get_moderator_name(),
            mentioned=['user'], text=summary_text,
            kind='final_summary', timestamp=time.time(),
        )
        saved = append_message(self.chat_id, msg)
        # 同步存到 meta.final_summary,旧的"采纳/推翻"按钮可继续使用
        meta.final_summary = summary_text
        meta.status = 'active'
        update_chat(meta)
        self._publish_message_event(saved, finalized=True)
        self._publish_event(ChatEvent(
            type='chat_state', chat_id=self.chat_id,
            payload={'state': 'awaiting_user_after_vote', 'final_summary': summary_text},
        ))
        self._discussion_calls += 1

    # ---- direct relay (用户 @ 单个专家的旁路) ----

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
        self._publish_thought(f'用户直接 @ {ag.name},旁路主C')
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
            lines.append(f'_主C 合并思路:_ {result.merge_reasoning}')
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
            lines.append('_主C 对各 agent 异议的处理:_')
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
            label = cid_to_concept.get(v.voted_for_cid, v.voted_for_label)
            lines.append(f'- **{v.agent_name}** → **{v.voted_for_cid}** ({label}){change_tag}：{v.reason}')
            if v.changed_from_analysis and v.change_basis:
                lines.append(f'    依据：{v.change_basis}')
        return '\n'.join(lines)

    # 已删除：_handle_silent_round（v1.2 沉默轮）— v1.3 phase_proposal 取代之。
    # 需要回看历史实现：git checkout v1.2.0

    def _publish_thought(self, text: str) -> None:
        """主C 的思考过程（reason），作为可隐藏的 thought 消息推送."""
        if not text or not text.strip():
            return
        msg = ChatMessage(
            id='', chat_id=self.chat_id, role='moderator',
            sender_id=MODERATOR_ID, sender_name=get_moderator_name(),
            mentioned=[], text=text.strip(), kind='thought',
            timestamp=time.time(),
        )
        msg = append_message(self.chat_id, msg)
        self._publish_message_event(msg, finalized=True)

    # 已删除：_schedule_next_turn（v1.0-1.2 主C-as-dispatcher 调度）— v1.3 由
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

    # 已删除：_handle_route（v1.0-1.2 主C-as-dispatcher 单 agent 串行 routing）— v1.3 直接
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
        msgs.append(LlmMessage('user', f'## 群聊记录\n{chat_log}\n\n## 主C 对你的指令\n{decision.instruction or "请发表你的观点"}'))
        return msgs

    # 已删除：_handle_vote_request 和 _handle_final_summary（v1.0-1.2 串行投票 + 主C-as-dispatcher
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
            hint = '\n→ 提示：主C 输出格式异常，下一轮会自动重试。'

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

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
    add_overturned_proposal, get_overturned_proposals,
    archive_to_file,
)
from .host_caller import stream_agent_turn
from .llm_bridge import LlmMessage
from .moderator import (
    MODERATOR_ID, get_moderator_name,
    build_moderator_system_prompt, decide as moderator_decide,
    build_agent_chat_system_prompt,
)
from .repetition import RepetitionDetector
from .user_info import UserInfo, get_user_info


# 自我保护阈值
DISCUSSION_LIMIT = 20  # 讨论模式下累计 LLM 调用上限
EXECUTE_MAX_FAILURES_PER_AGENT = 2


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
        self._task_queue.put(('schedule', trigger))
        return msg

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
        self._task_queue.put(('schedule', '用户已恢复讨论，请继续。'))

    def cancel_current(self) -> None:
        """强制中断当前正在 stream 的 agent 输出。"""
        self._cancel_current.set()
        self._user_just_spoke.set()
        self._publish_system_notice('⏹️ 已请求中断当前轮次。')

    def request_vote(self) -> None:
        """用户主动按"开始投票"按钮。"""
        self._task_queue.put(('schedule', '用户请求立即发起投票（vote_request）'))

    def request_force_close(self) -> None:
        """用户主动按"采纳当前讨论"按钮，要求立即出最终汇总。"""
        self._task_queue.put(('schedule', '用户请求立即给出最终汇总（final_summary）'))

    def request_overturn(self) -> None:
        """用户推翻投票结果。"""
        # 保存当前 final_summary 到 overturned 列表
        meta = get_chat(self.chat_id)
        if meta and meta.final_summary:
            add_overturned_proposal(self.chat_id, {
                'recommended_plan': meta.final_summary,
                'vote_round': meta.vote_round,
            })
            meta.final_summary = ''
            meta.status = 'active'
            update_chat(meta)
        self._task_queue.put(('schedule', '用户推翻了上一轮方案。请进入新一轮讨论，方案方向必须与已推翻方案不同。'))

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
        while not self._stopping:
            try:
                action, payload = self._task_queue.get(timeout=1.0)
            except Empty:
                continue
            if action == 'quit':
                return
            if action == 'schedule':
                self._schedule_in_progress.set()
                self._publish_running_state(True)
                try:
                    self._schedule_next_turn(triggered_by_user_request=payload)
                except Exception as e:
                    self._publish_error(str(e), traceback.format_exc())
                finally:
                    self._schedule_in_progress.clear()
                    # 仅当 task_queue 没有后续 schedule 任务时，标记为非 running
                    has_more = any(
                        self._task_queue.queue[i][0] == 'schedule'  # type: ignore[attr-defined]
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

    def _schedule_next_turn(self, triggered_by_user_request: Optional[str] = None) -> None:
        meta = get_chat(self.chat_id)
        if not meta:
            return
        if meta.status != 'active':
            return
        # 暂停态：一律不调度，避免投票完成的 schedule（带 trigger）绕过暂停继续输出 final_summary
        # （resume()/submit_user_message() 会把 paused 设回 False 再 put schedule，所以不会卡死）
        if meta.paused:
            return
        # 已经收口（final_summary 已出）→ 等用户操作（采纳/推翻/继续讨论），不再自动调度
        if meta.final_summary and not triggered_by_user_request:
            return
        # 进入新一轮调度，清掉中断信号：
        # - _user_just_spoke：主C 已经看到/识别了用户的新消息
        # - _cancel_current：上一次 cancel 已经作废（如果当时没 stream 在跑，标志会一直 set，
        #   下一轮 agent 第一个 token 就会被错误打断成 "(无输出)（已被用户打断）"）
        self._user_just_spoke.clear()
        self._cancel_current.clear()

        # 自我保护：讨论调用阈值
        # 每次触发后把"下次提示阈值"往上抬 20，避免用户答应继续后又被立刻拦下来
        if self._discussion_calls >= self._next_warning_threshold and not triggered_by_user_request:
            self._publish_system_notice(
                f'已经累计 {self._discussion_calls} 次讨论调用未收口（阈值 {self._next_warning_threshold}），'
                f'主C 求助 {self._user_info.nickname}'
            )
            triggered_by_user_request = (
                f'已累计 {self._discussion_calls} 次讨论调用，请你输出 ask_user，建议 '
                f'{self._user_info.nickname} 决定：继续讨论 / 立即投票 / 收口。'
            )
            # 下一次警告阈值 = 当前 + 20（"再给 20 轮"）
            self._next_warning_threshold = self._discussion_calls + DISCUSSION_LIMIT

        # 这里只用来确保 endpoint 可用 + 触发自动发现；具体调 LLM 时按角色分流
        self._ensure_endpoint()
        member_agents = self._resolve_members(meta)
        history = list_messages(self.chat_id)

        # 构造主C 的 system prompt
        moderator_prompt = build_moderator_system_prompt(
            user_info=self._user_info,
            members=member_agents,
            initial_topic=meta.initial_topic,
            overturned_proposals=get_overturned_proposals(self.chat_id),
            vote_round=meta.vote_round,
        )

        # 主C 用秘书设置的模型（默认 senseaudio-s2）
        moderator_endpoint = self._moderator_endpoint()
        decision = moderator_decide(
            endpoint=moderator_endpoint,
            user_info=self._user_info,
            members=member_agents,
            moderator_system_prompt=moderator_prompt,
            history=history,
            triggered_by_user_request=triggered_by_user_request,
        )
        self._discussion_calls += 1  # 主C 自身的 LLM 调用也计入

        # 主C 的思考过程（reason）作为可折叠的 thought 消息推送
        thought_parts = []
        if decision.reason:
            thought_parts.append(f'选择理由：{decision.reason}')
        thought_parts.append(f'下一步动作：{decision.action} | 模式：{decision.mode}')
        if decision.next_speaker:
            thought_parts.append(f'指派给：{decision.speaker_name or decision.next_speaker}')
        self._publish_thought('\n'.join(thought_parts))

        # say_to_user 是主C 的"过场白"；当 action 是 ask_user / final_summary 时，
        # instruction 本身就是给用户的正文，没必要再重复一段同语义的过场白
        skip_say = decision.action in {'ask_user', 'final_summary', 'halt'}
        # 同时检测 say_to_user 与 instruction 高度相似（防止主C 自己重复话）
        if decision.say_to_user and decision.instruction:
            if _texts_too_similar(decision.say_to_user, decision.instruction):
                skip_say = True
        if decision.say_to_user and not skip_say:
            self._publish_moderator_msg(decision.say_to_user, kind='message')

        # 路由到下一步
        if decision.action == 'final_summary':
            self._handle_final_summary(meta, decision)
            return

        if decision.action == 'ask_user':
            self._publish_moderator_msg(
                decision.instruction or '主C 请求用户决策',
                kind='message',
                mentioned=['user'],
            )
            return

        if decision.action == 'vote_request':
            self._handle_vote_request(meta, member_agents, decision)
            return

        if decision.action == 'halt':
            self._publish_system_notice(f'主C halt: {decision.reason}')
            return

        # 默认 route
        self._handle_route(meta, member_agents, decision)

    def _resolve_members(self, meta: ChatMeta) -> List[AgentInstance]:
        agents = []
        for m in meta.members:
            if m.agent_id == MODERATOR_ID:
                continue
            a = next((x for x in self._all_agents if x.id == m.agent_id), None)
            if a:
                agents.append(a)
        return agents

    def _handle_route(self, meta: ChatMeta, members: List[AgentInstance], decision) -> None:
        target_id = decision.next_speaker.strip()
        if target_id == 'user':
            self._publish_moderator_msg(
                decision.instruction or '主C 请你发言',
                kind='message',
                mentioned=['user'],
            )
            return

        agent = next((a for a in members if a.id == target_id), None)
        if agent is None:
            # 主C 选了不存在的 agent，退化为 ask_user
            self._publish_moderator_msg(
                f'主C 想让 agent {target_id} 发言，但 ta 不在群里。{self._user_info.nickname}，请指示。',
                kind='message',
                mentioned=['user'],
            )
            return

        # 先发一条主C 的"@agent ..." 消息（让用户在 UI 看到调度）
        moderator_routing_msg = self._publish_moderator_msg(
            decision.instruction or f'@{agent.name} 请发言',
            kind='message',
            mentioned=[agent.id],
        )

        # 让目标 agent 真发言（流式）
        self._stream_agent_response(agent, decision, members, meta)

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
            # 重复检测
            if self._repetition.add(text):
                self._publish_system_notice('检测到讨论陷入循环，建议进入投票或换角度（主C 将处理）')
                self._task_queue.put(('schedule',
                    '检测到重复观点。请输出 vote_request 或 ask_user，引导讨论收敛。'))
                return
            # 计数
            if decision.mode == 'chat':
                self._discussion_calls += 1
            # 被用户打断 → 不再走预设流程，让"用户刚说话"的 schedule 任务接手
            if interrupted:
                self._cancel_current.clear()
                # _user_just_spoke 由 submit_user_message / pause 自动触发，不在这里清
                return
            # 自动调度下一轮：投票模式下不要 push（_handle_vote_request 会统一收尾）
            is_vote_ballot = isinstance(decision, _VoteBallotDecision)
            if not is_vote_ballot:
                self._task_queue.put(('schedule', None))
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
        sys_prompt = build_agent_chat_system_prompt(
            agent=agent,
            user_info=self._user_info,
            teammates=members,
            initial_topic=meta.initial_topic,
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

    def _handle_vote_request(self, meta: ChatMeta, members: List[AgentInstance], decision) -> None:
        # 主C 发起投票公告
        prompt_text = decision.instruction or '请各位明确表态，支持哪个方案 + 一句理由。'
        self._publish_moderator_msg(
            prompt_text,
            kind='vote_request',
            mentioned=[a.id for a in members],
        )
        meta.vote_round += 1
        update_chat(meta)
        # 让所有 agent 依次投票（串行，避免乱序）
        for agent in members:
            ballot_decision = decision  # 复用 mode/instruction
            try:
                self._stream_agent_response(agent, _VoteBallotDecision(prompt_text), members, meta)
            except Exception as e:
                self._publish_error(f'agent {agent.name} 投票失败: {e}', traceback.format_exc())
        # 投票收完，让主C 自己出最终汇总
        self._task_queue.put(('schedule', '所有 agent 已投票完毕。请基于上方投票内容，输出 final_summary（少数服从多数；平票则 ask_user）。'))

    def _handle_final_summary(self, meta: ChatMeta, decision) -> None:
        summary_text = decision.instruction or '（主C 未给出汇总内容）'
        msg = ChatMessage(
            id='', chat_id=self.chat_id, role='moderator',
            sender_id=MODERATOR_ID, sender_name=get_moderator_name(),
            mentioned=['user'],
            text=summary_text,
            kind='final_summary',
            timestamp=time.time(),
        )
        msg = append_message(self.chat_id, msg)
        meta.final_summary = summary_text
        meta.status = 'active'  # 不解散，等用户决定（采纳/推翻/解散）
        update_chat(meta)
        self._publish_message_event(msg, finalized=True)
        self._publish_event(ChatEvent(
            type='chat_state', chat_id=self.chat_id,
            payload={'state': 'awaiting_user_after_vote', 'final_summary': summary_text},
        ))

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


# 简单的 _VoteBallotDecision 包装，让 _stream_agent_response 把投票当做"发言"处理
class _VoteBallotDecision:
    def __init__(self, instruction: str):
        self.action = 'route'
        self.mode = 'chat'
        self.next_speaker = ''
        self.speaker_name = ''
        self.instruction = f'[投票请求] {instruction}\n请明确表态：你支持哪个方案？一句理由。'
        self.say_to_user = ''
        self.reason = ''
        self.raw = ''

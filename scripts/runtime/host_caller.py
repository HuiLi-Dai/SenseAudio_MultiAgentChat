"""混合调用器：根据 mode 路由到 LLM 直调或 OpenClaw 子进程。

关键点：
- 给业务层提供统一接口 stream_agent_turn(...)
- mode='chat' → 直调 LLM（流式）
- mode='execute' → openclaw 子进程（一次性返回，封装成"伪流"）
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, List

from .agent_loader import AgentInstance
from .bridge_discovery import AgentEndpoint
from .llm_bridge import LlmMessage, call_llm_stream
from .openclaw_bridge import call_agent_execute, is_openclaw_available


@dataclass
class TurnResult:
    text: str
    mode: str               # 'chat' / 'execute'
    ok: bool
    error: str = ''
    llm_calls: int = 1      # 实际 LLM 调用次数（计入自我保护阈值）


def stream_agent_turn(
    *,
    agent: AgentInstance,
    history_messages: List[LlmMessage],
    mode: str,
    endpoint: AgentEndpoint,
    chat_message_for_execute: str = '',
) -> Iterator[str]:
    """流式生成一轮 agent 发言的 token。

    history_messages 已包含 system prompt（含群聊纪律 + 该 agent 人设）+ 上下文。
    chat_message_for_execute 是 execute 模式下传给 openclaw 的最终一句话。

    execute 模式下不设外部 timeout：claw 自身有超时控制，长任务链耗时是正常的。
    openclaw 子进程的原始 stderr 会原样回显到 UI，便于定位 401/auth 等真实错误。
    """
    if mode == 'execute':
        if not is_openclaw_available():
            yield '[执行模式不可用：未安装 openclaw CLI，已退化为讨论模式]\n'
            yield from call_llm_stream(endpoint, history_messages)
            return

        message = chat_message_for_execute or _last_user_text(history_messages)
        result = call_agent_execute(agent_id=agent.id, message=message)
        if not result.ok:
            # 401/auth 这类错误重试也救不回来，且任务链可能很长——不再自动重试。
            # 把 openclaw 自己的 stderr 完整抛回，让用户看清根因。
            yield f'[执行失败]\n{result.error}'
            return
        yield result.text
        return

    # 默认 chat 模式
    yield from call_llm_stream(endpoint, history_messages)


def _last_user_text(history: List[LlmMessage]) -> str:
    for m in reversed(history):
        if m.role == 'user':
            return m.content if isinstance(m.content, str) else json.dumps(m.content, ensure_ascii=False)
    return ''


# 兜底导入修复
import json  # noqa: E402

"""讨论模式：直调 OpenAI-compat /chat/completions（流式）。

用 Python 标准库 urllib 实现 + certifi 提供 CA bundle。
为啥要 certifi：通过 `python -m venv` 在 macOS 装的 venv 默认沿用 Apple 官方
Python 的 SSL 配置，但官方 Python 安装包默认不部署 CA 证书，需要手动跑
`Install Certificates.command`。我们不能假设用户跑过那玩意，所以显式带一份
certifi 的 cacert.pem，调 https 时 100% 不会报
`[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate`。
"""
from __future__ import annotations

import json
import socket
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Iterator, List, Optional

from .bridge_discovery import AgentEndpoint

# v2.1.0 R1: 防 LLM 网络调用断网时卡死无限等。
# urlopen 的 timeout 参数实际是 socket-level timeout(connect + 每次 read 都受约束),
# 但 SSL handshake / DNS 等阶段可能仍有阻塞窗口。多保一层全局 socket default timeout
# 作为兜底,确保任何 socket 操作都不会等超过这个值。
# 之前 default 60s + 无 socket default → 断网时 TCP connect 阶段可能卡几分钟。
_DEFAULT_LLM_TIMEOUT_S = 20
socket.setdefaulttimeout(30)  # 全局兜底,远高于单次 LLM timeout


def _build_ssl_context() -> ssl.SSLContext:
    """优先用 certifi 的 CA；certifi 不可用时退化到 Python 默认（已经修过 cert 的环境也能跑）。"""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


_SSL_CTX = _build_ssl_context()


@dataclass
class LlmMessage:
    role: str  # 'system' | 'user' | 'assistant'
    content: str  # 文本，或 OpenAI 多模态格式的 list（图片场景）


def _to_openai_messages(messages: List[LlmMessage]) -> list:
    out = []
    for m in messages:
        # content 可能是 str 或 list（多模态）
        if isinstance(m.content, list):
            out.append({'role': m.role, 'content': m.content})
        else:
            out.append({'role': m.role, 'content': str(m.content)})
    return out


def call_llm_stream(
    endpoint: AgentEndpoint,
    messages: List[LlmMessage],
    timeout: int = _DEFAULT_LLM_TIMEOUT_S,
    max_retries: int = 1,
) -> Iterator[str]:
    """流式调用 LLM，yield 出每个 token (delta.content)。

    失败自动重试 max_retries 次。
    v2.1.0 R1: timeout 默认从 60 缩到 20s,防断网卡死(之前 sealed_rounds 调用方传 30/45,
    现在统一 20 作为兜底底线)。
    """
    payload = json.dumps({
        'model': endpoint.model,
        'messages': _to_openai_messages(messages),
        'stream': True,
    }, ensure_ascii=False).encode('utf-8')

    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {endpoint.api_key}',
        'Accept': 'text/event-stream',
    }

    # 网关限流(ref_code 400015 / HTTP 429 / 5xx) — 用指数 backoff 长重试。
    # 鉴权 / 模型未找到 这种永久失败错误 — 用短重试就别浪费。
    # 限流 backoff schedule:2s → 5s → 10s → 20s(最多 4 次重试,~37s 兜底)
    rate_limit_backoffs = [2.0, 5.0, 10.0, 20.0]
    last_err = None
    rate_limit_idx = 0
    total_attempts = max_retries + 1
    attempt = 0
    while attempt < total_attempts:
        try:
            req = urllib.request.Request(
                f'{endpoint.base_url}/chat/completions',
                data=payload,
                headers=headers,
                method='POST',
            )
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
                yield from _parse_sse(resp)
                return
        except urllib.error.HTTPError as e:
            body = e.read().decode('utf-8', errors='replace')[:500]
            last_err = RuntimeError(f'LLM HTTP {e.code}: {body}')
            # 限流类:HTTP 429 或 HTTP 400 含 ref_code 400015 / "已达到最大并发"
            is_rate_limit = (
                e.code == 429
                or (e.code == 400 and ('400015' in body or '已达到最大并发' in body))
                or e.code >= 500
            )
            if is_rate_limit and rate_limit_idx < len(rate_limit_backoffs):
                backoff = rate_limit_backoffs[rate_limit_idx]
                rate_limit_idx += 1
                time.sleep(backoff)
                # 限流不消耗 max_retries 名额 — 用单独计数,直到 backoff schedule 用完
                continue
            # 非限流的常规错误 → 走原 max_retries 短重试逻辑
        except Exception as e:
            last_err = e
        attempt += 1
        if attempt < total_attempts:
            time.sleep(0.5)
    raise last_err if last_err else RuntimeError('LLM call failed')


def _parse_sse(resp) -> Iterator[str]:
    """解析 SSE 流，按 OpenAI 格式 yield delta.content。"""
    for raw_line in resp:
        line = raw_line.decode('utf-8', errors='replace').strip()
        if not line or not line.startswith('data:'):
            continue
        data = line[len('data:'):].strip()
        if data == '[DONE]':
            return
        try:
            obj = json.loads(data)
        except Exception:
            continue
        choices = obj.get('choices') or []
        if not choices:
            continue
        delta = choices[0].get('delta') or {}
        content = delta.get('content')
        if content:
            yield content


def call_llm_blocking(
    endpoint: AgentEndpoint,
    messages: List[LlmMessage],
    timeout: int = _DEFAULT_LLM_TIMEOUT_S,
    max_retries: int = 1,
) -> str:
    """非流式版本：用于首席秘书自己内部判断（不需要给前端推送的场景）。
    v2.1.0 R1: timeout 默认 20s,防断网卡死。"""
    return ''.join(call_llm_stream(endpoint, messages, timeout, max_retries))


if __name__ == '__main__':
    from .bridge_discovery import discover_endpoint
    ep = discover_endpoint()
    if not ep:
        print('No endpoint, can not test.')
    else:
        print(f'Test against {ep.source} / {ep.model}')
        msgs = [LlmMessage('user', '只回答"OK"两个字')]
        text = ''
        for tok in call_llm_stream(ep, msgs):
            text += tok
            print(tok, end='', flush=True)
        print(f'\n[done, len={len(text)}]')

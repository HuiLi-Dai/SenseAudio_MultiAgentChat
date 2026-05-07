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
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Iterator, List, Optional

from .bridge_discovery import AgentEndpoint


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
    timeout: int = 60,
    max_retries: int = 1,
) -> Iterator[str]:
    """流式调用 LLM，yield 出每个 token (delta.content)。

    失败自动重试 max_retries 次。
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

    last_err = None
    for attempt in range(max_retries + 1):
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
            last_err = RuntimeError(
                f'LLM HTTP {e.code}: {e.read().decode("utf-8", errors="replace")[:500]}'
            )
        except Exception as e:
            last_err = e
        if attempt < max_retries:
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
    timeout: int = 60,
    max_retries: int = 1,
) -> str:
    """非流式版本：用于主C 自己内部判断（不需要给前端推送的场景）。"""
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

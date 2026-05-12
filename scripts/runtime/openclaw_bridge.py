"""执行模式：通过 `openclaw agent --agent X --json -m "..."` 子进程调度。

OpenClaw CLI 会跑完整的 agent pipeline：
- 加载 agent 完整状态（包括 MEMORY）
- 提供 211 个 skill 的工具能力
- 工具调用循环
- 写回 agent MEMORY

代价是慢（5-15s/轮）。仅在首席秘书判定 mode='execute' 时使用。

----

Auth 修复说明（很坑，记录下来）：

openclaw CLI 读 `~/.openclaw/openclaw.json`（不是 `~/.audioclaws/`），那里的
`models.providers.senseaudio` 写死了一个早就过期的 sk- key + 错误的 baseUrl
`https://api.senseaudio.cn/v1`（生产域），导致一直 401。

修复方案：每次执行前 self-heal 这份配置：
  1. baseUrl 改成 audioclaw-llm-proxy.json 里的真实 staging URL
  2. apiKey 改成 `${SENSEAUDIO_API_KEY}` 占位符（让 env 注入接管）
  3. api 改成 `openai-completions`（staging 支持的协议）
  4. 注入 SENSEAUDIO_API_KEY 环境变量

幂等：值一致就不写盘。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


OPENCLAW_BIN_CANDIDATES = [
    '/opt/homebrew/bin/openclaw',
    '/usr/local/bin/openclaw',
    'openclaw',  # PATH
]


def _find_openclaw_bin() -> Optional[str]:
    for c in OPENCLAW_BIN_CANDIDATES:
        if c.startswith('/'):
            if Path(c).exists():
                return c
        else:
            p = shutil.which(c)
            if p:
                return p
    return None


@dataclass
class OpenClawResult:
    ok: bool
    text: str
    raw: dict
    error: str = ''


def _ensure_openclaw_provider_config(base_url: str) -> None:
    """修补 ~/.openclaw/openclaw.json，让 senseaudio provider 指向我们的 staging endpoint。

    - baseUrl 用 proxy 文件里的真实 URL（同步给 chat 模式）
    - apiKey 改为 ${SENSEAUDIO_API_KEY} 占位符，让 env 注入生效
    - api 用 openai-completions（staging 支持的协议）

    幂等：只在值不一致时写。
    """
    cfg_path = Path.home() / '.openclaw' / 'openclaw.json'
    if not cfg_path.exists():
        return
    try:
        cfg = json.loads(cfg_path.read_text())
    except Exception:
        return
    providers = cfg.get('models', {}).get('providers')
    if not isinstance(providers, dict):
        return
    sa = providers.get('senseaudio')
    if not isinstance(sa, dict):
        return
    desired = {
        'baseUrl': base_url,
        'apiKey': '${SENSEAUDIO_API_KEY}',
        'api': 'openai-completions',
    }
    if all(sa.get(k) == v for k, v in desired.items()):
        return
    sa.update(desired)
    tmp = cfg_path.with_suffix('.tmp')
    tmp.write_text(json.dumps(cfg, indent=2))
    try:
        tmp.chmod(0o600)
    except Exception:
        pass
    tmp.replace(cfg_path)


def call_agent_execute(
    agent_id: str,
    message: str,
    extra_args: Optional[list] = None,
) -> OpenClawResult:
    """让 agent 在执行模式下运行一轮。

    不设外部 timeout：claw 自身有超时控制，长任务链耗时长是正常的。
    子进程异常和非零退出原样把 stderr/stdout 抛回，方便定位 401 等真实错误。
    """
    bin_path = _find_openclaw_bin()
    if not bin_path:
        return OpenClawResult(
            ok=False, text='', raw={},
            error='未找到 openclaw CLI。请安装 OpenClaw 或将 audioclaw CLI 加入 PATH。'
        )

    cmd = [bin_path, 'agent', '--agent', agent_id, '--json', '-m', message]

    env = os.environ.copy()
    try:
        from .bridge_discovery import discover_endpoint
        ep = discover_endpoint()
        if ep:
            # 1. self-heal openclaw 自己的 senseaudio provider 配置（baseUrl + apiKey 占位符）
            _ensure_openclaw_provider_config(ep.base_url)
            # 2. 注入 env 让占位符解析到真实 token
            env['SENSEAUDIO_API_KEY'] = ep.api_key
            # 注：不传 --model 覆盖。openclaw 默认走 `senseaudio-vl-1.0-260319`，
            # 这个模型在 staging endpoint 上能正常用。强行 --model senseaudio-s2
            # 会触发 "Unknown model" fallback，反而把请求引向坏路径。
    except Exception:
        pass

    if extra_args:
        cmd.extend(extra_args)

    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, check=False, env=env,
        )
    except Exception as e:
        # 子进程级异常（找不到二进制、权限、信号等）。原样抛出。
        return OpenClawResult(ok=False, text='', raw={}, error=f'{type(e).__name__}: {e}')

    if proc.returncode != 0:
        # 不截断、不包装：把 openclaw 自己的 stderr/stdout 都抛回去，UI 直接显示。
        err_parts = []
        if proc.stderr:
            err_parts.append(proc.stderr.rstrip())
        if proc.stdout:
            err_parts.append(proc.stdout.rstrip())
        raw_err = '\n'.join(p for p in err_parts if p) or f'openclaw exit={proc.returncode} (no output)'
        return OpenClawResult(ok=False, text='', raw={}, error=raw_err)

    raw_text = proc.stdout.strip()
    obj: dict = {}
    try:
        obj = json.loads(raw_text) if raw_text else {}
    except Exception:
        # openclaw 输出不是合法 JSON，直接当文本返
        return OpenClawResult(ok=True, text=raw_text, raw={'raw_stdout': raw_text})

    # 子进程退出 0 不代表 agent 真的成功——openclaw 即便底层 API 返了 4xx/5xx，
    # 仍会把错误文本塞进 payloads 然后正常退出。检查 meta.stopReason 才是真信号。
    meta = obj.get('meta') if isinstance(obj.get('meta'), dict) else {}
    if meta.get('stopReason') == 'error':
        agent_err = ''
        payloads = obj.get('payloads')
        if isinstance(payloads, list) and payloads:
            agent_err = '\n'.join(p.get('text', '') for p in payloads if isinstance(p, dict)).strip()
        if not agent_err:
            agent_err = (meta.get('finalAssistantVisibleText') or
                         meta.get('finalAssistantRawText') or
                         '(openclaw stopReason=error 但无错误文本)')
        # 常见可读化提示
        hint = ''
        low = agent_err.lower()
        if '400 status code' in low or '积分不足' in agent_err:
            hint = '\nℹ 看上去是 SenseAudio API 端的错误（额度/配额/请求体）。建议直接 curl 一下确认: \n'\
                   '  curl -X POST "https://staging.platform.senseaudio.cn/v1/chat/completions" \\\n'\
                   '    -H "Authorization: Bearer <key>" -H "Content-Type: application/json" \\\n'\
                   '    -d \'{"model":"senseaudio-s2","messages":[{"role":"user","content":"hi"}],"max_tokens":1}\''
        elif '401' in low:
            hint = '\nℹ 鉴权失败。检查 ~/.audioclaws/audioclaw-llm-proxy.json 的 apiKey 是否过期。'
        return OpenClawResult(ok=False, text='', raw=obj, error=f'{agent_err}{hint}')

    text = ''
    # openclaw --json 实际形如:
    #   {"payloads": [{"text": "...", "mediaUrl": null}, ...],
    #    "meta": {"finalAssistantVisibleText": "...", ...}}
    payloads = obj.get('payloads')
    if isinstance(payloads, list) and payloads:
        parts = [p.get('text', '') for p in payloads if isinstance(p, dict)]
        text = '\n'.join(p for p in parts if p).strip()
    if not text:
        meta = obj.get('meta') if isinstance(obj.get('meta'), dict) else {}
        for k in ('finalAssistantVisibleText', 'finalAssistantRawText', 'finalPromptText'):
            v = meta.get(k)
            if isinstance(v, str) and v.strip():
                text = v.strip()
                break
    if not text:
        # 旧/异版回退：顶层或嵌套字段
        for k in ('text', 'content', 'reply', 'output', 'message'):
            v = obj.get(k)
            if isinstance(v, str) and v.strip():
                text = v.strip()
                break
        if not text:
            nested = obj.get('response') or obj.get('result') or {}
            if isinstance(nested, dict):
                for k in ('text', 'content', 'reply'):
                    v = nested.get(k)
                    if isinstance(v, str) and v.strip():
                        text = v.strip()
                        break
    if not text:
        text = raw_text  # 兜底

    return OpenClawResult(ok=True, text=text, raw=obj)


def is_openclaw_available() -> bool:
    return _find_openclaw_bin() is not None


if __name__ == '__main__':
    print(f'openclaw available: {is_openclaw_available()}')
    if is_openclaw_available():
        print(f'binary: {_find_openclaw_bin()}')

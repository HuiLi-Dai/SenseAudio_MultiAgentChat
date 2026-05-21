"""LLM endpoint 发现链：env > AudioclawProcessEnv > AudioclawConfig > SenseAudio 云端 fallback。

复用与 voice skill 同样的设计哲学：让 skill 在任何用户机器上"装上即用"。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class AgentEndpoint:
    base_url: str
    api_key: str
    model: str
    source: str

    def masked_key(self) -> str:
        if len(self.api_key) >= 16:
            return f'{self.api_key[:8]}...{self.api_key[-4:]}'
        return 'short-key'

    def with_model(self, model_id: Optional[str]) -> 'AgentEndpoint':
        """返回一个新的 endpoint，仅 model 字段被替换；base_url / api_key 共享。

        per-agent 模型路由的核心：audioclaw 网关是统一 baseUrl + 按 model 字段路由，
        所以"换模型"只是构造一个 model 不同的 endpoint，发请求时 body 里的
        `model` 字段不一样，其它什么都不动。
        """
        if not model_id or model_id == self.model:
            return self
        return AgentEndpoint(
            base_url=self.base_url,
            api_key=self.api_key,
            model=model_id,
            source=f'{self.source} (override: {model_id})',
        )


class DiscoverySource:
    name: str = 'abstract'

    def discover(self) -> Optional[AgentEndpoint]:
        raise NotImplementedError


class EnvDiscovery(DiscoverySource):
    """1. 从环境变量读取 Claw 注入的 endpoint."""
    name = 'env'

    def discover(self) -> Optional[AgentEndpoint]:
        base_url = os.environ.get('CLAW_AGENT_BASE_URL')
        api_key = os.environ.get('CLAW_AGENT_API_KEY')
        model = os.environ.get('CLAW_AGENT_MODEL')
        if base_url and api_key:
            return AgentEndpoint(
                base_url=base_url.rstrip('/'),
                api_key=api_key,
                model=model or 'senseaudio-vl-1.0-260319',
                source='env:CLAW_AGENT_*',
            )
        return None


def _resolve_env_template(s: str) -> str:
    """处理 ${VAR} 模板。"""
    if not s:
        return s
    def repl(m):
        return os.environ.get(m.group(1), m.group(0))
    return re.sub(r'\$\{([A-Z0-9_]+)\}', repl, s)


class AudioclawLlmProxyAdapter(DiscoverySource):
    """读 ~/.audioclaws/audioclaw-llm-proxy.json — audioclaw **真正在用** 的 LLM endpoint。

    这是最权威的来源：audioclaw 自己也读这个文件来确定 endpoint + 长效 token + model。
    优先级最高（仅次于 env 注入）。
    """
    name = 'audioclaw-llm-proxy'
    config_paths = [
        Path.home() / '.audioclaws' / 'audioclaw-llm-proxy.json',
    ]

    def discover(self) -> Optional[AgentEndpoint]:
        for path in self.config_paths:
            if not path.exists():
                continue
            try:
                cfg = json.loads(path.read_text(encoding='utf-8'))
            except Exception:
                continue
            base_url = (cfg.get('baseUrl') or '').strip()
            api_key = (cfg.get('apiKey') or '').strip()
            model = (cfg.get('modelId') or cfg.get('model') or '').strip()
            if not (base_url and api_key and model):
                continue
            if '${' in base_url or '${' in api_key:
                continue
            return AgentEndpoint(
                base_url=base_url.rstrip('/'),
                api_key=api_key,
                model=model,
                source=f'audioclaw-llm-proxy:{path.name}',
            )
        return None


def _read_audioclaw_process_env() -> dict:
    """从运行中的 audioclaw 进程读取它的环境变量（含临时鉴权 token）。

    macOS 上 `ps eaxww` 会暴露进程的环境变量。
    audioclaw 启动时会把 SENSEAUDIO_API_KEY 等 token 注入自己的进程 env。
    我们的 daemon 跑在外面读不到，必须跨进程读。
    """
    try:
        out = subprocess.run(
            ['ps', 'eaxww'], capture_output=True, text=True, timeout=3,
        ).stdout
    except Exception:
        return {}
    # 找包含 'sowork' 或 'AudioClaw' 的进程行（兼容新旧版本）
    for line in out.splitlines():
        if 'sowork' not in line and 'AudioClaw' not in line:
            continue
        # 行格式：PID ... COMMAND ...key=val key=val...
        # 简单粗暴：抓所有 KEY=VALUE 形式（KEY 大写下划线）
        env = {}
        for tok in line.split():
            if '=' in tok and re.match(r'^[A-Z][A-Z0-9_]*=', tok):
                k, v = tok.split('=', 1)
                env[k] = v
        if env:
            return env
    return {}


class AudioclawProcessEnvAdapter(DiscoverySource):
    """从运行中的 audioclaw 进程读 SENSEAUDIO_API_KEY，跑 platform.senseaudio.cn"""
    name = 'audioclaw-process'

    def discover(self) -> Optional[AgentEndpoint]:
        env = _read_audioclaw_process_env()
        api_key = env.get('SENSEAUDIO_API_KEY') or env.get('AUDIOCLAW_LLM_API_KEY')
        base_url = env.get('AUDIOCLAW_LLM_BASE_URL') or 'https://platform.senseaudio.cn/v1'
        model = env.get('AUDIOCLAW_LLM_MODEL') or 'senseaudio-vl-1.0-260319'
        if not api_key:
            return None
        return AgentEndpoint(
            base_url=base_url.rstrip('/'),
            api_key=api_key,
            model=model,
            source='audioclaw-process-env',
        )


class AudioclawAdapter(DiscoverySource):
    """2. 从 ~/.audioclaws/openclaw.json 读 audioclaw provider 的 endpoint."""
    name = 'audioclaw'
    config_paths = [
        Path.home() / '.audioclaws' / 'openclaw.json',
        Path.home() / '.audioclaws' / 'openclaw.json.bak',
    ]

    def discover(self) -> Optional[AgentEndpoint]:
        for path in self.config_paths:
            if not path.exists():
                continue
            try:
                cfg = json.loads(path.read_text(encoding='utf-8'))
            except Exception:
                continue
            providers = cfg.get('models', {}).get('providers', {}) or {}
            ordered = ['audioclaw'] + [k for k in providers.keys() if k != 'audioclaw']
            for prov_name in ordered:
                prov = providers.get(prov_name) or {}
                if prov.get('api') != 'openai-completions':
                    continue
                base_url = _resolve_env_template(prov.get('baseUrl', ''))
                api_key = _resolve_env_template(prov.get('apiKey', ''))
                if not (base_url and api_key):
                    continue
                # 模板未解析（比如 ${...} 还在）跳过
                if '${' in base_url or '${' in api_key:
                    continue
                models = prov.get('models') or []
                model_id = ''
                if models and isinstance(models[0], dict):
                    model_id = models[0].get('id', '')
                if not model_id:
                    model_id = (cfg.get('agents', {})
                                .get('defaults', {})
                                .get('model', {})
                                .get('primary')
                                or 'senseaudio-vl-1.0-260319')
                # 去掉 audioclaw/ 前缀（如果有）
                model_id = re.sub(r'^audioclaw/', '', str(model_id))
                if model_id == 'audioclaw-current':
                    model_id = 'senseaudio-vl-1.0-260319'
                return AgentEndpoint(
                    base_url=base_url.rstrip('/'),
                    api_key=api_key,
                    model=model_id,
                    source=f'audioclaw:{path.name}:{prov_name}',
                )
        return None


class SenseAudioCloudFallback(DiscoverySource):
    """3. SenseAudio 云端兜底：用户提供 SENSEAUDIO_API_KEY 即可。"""
    name = 'senseaudio-cloud'

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: str = 'https://platform.senseaudio.cn/v1',
        model: str = 'senseaudio-vl-1.0-260319',
    ):
        self.api_key = api_key or os.environ.get('SENSEAUDIO_API_KEY')
        self.base_url = base_url.rstrip('/')
        self.model = model

    def discover(self) -> Optional[AgentEndpoint]:
        if not self.api_key:
            return None
        return AgentEndpoint(
            base_url=self.base_url,
            api_key=self.api_key,
            model=self.model,
            source='senseaudio-cloud-fallback',
        )


def discover_endpoint() -> Optional[AgentEndpoint]:
    """每次调用都重新探测（不缓存），保证 audioclaw 重新登录后立即拿到新 token。"""
    sources = [
        EnvDiscovery(),                  # CLAW_AGENT_*（用户/Claw 显式注入；最高优先级）
        AudioclawLlmProxyAdapter(),      # ~/.audioclaws/audioclaw-llm-proxy.json — audioclaw 真正在用的长效 endpoint
        AudioclawProcessEnvAdapter(),    # 从 audioclaw 进程读 env（启动时快照，作为兜底）
        AudioclawAdapter(),              # openclaw.json（一般是 ${...} 模板，多数情况用不上）
        SenseAudioCloudFallback(),       # SENSEAUDIO_API_KEY env（用户手填）
    ]
    for src in sources:
        ep = src.discover()
        if ep:
            return ep
    return None


if __name__ == '__main__':
    ep = discover_endpoint()
    if ep:
        print(f'Discovered endpoint:')
        print(f'  source:  {ep.source}')
        print(f'  base_url:{ep.base_url}')
        print(f'  model:   {ep.model}')
        print(f'  api_key: {ep.masked_key()}')
    else:
        print('No endpoint discovered. Set CLAW_AGENT_BASE_URL+CLAW_AGENT_API_KEY')
        print('or SENSEAUDIO_API_KEY, or have AudioClaw installed.')

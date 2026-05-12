"""动态模型探测 + 缓存。

设计:
  - 启动时(后台线程)对候选 model id 池逐个 probe staging 网关 /chat/completions,
    HTTP 200 的进入"已验证可用"列表。
  - 结果落 cache (~/.audioclaws/multiagentchat/cache/models.json),TTL 24h。
  - cache 命中且未过期 → list_models() 直接读 cache,启动不阻塞。
  - cache miss / 过期 → 后台异步 probe,前端先看到 fallback 硬编码列表;probe 完成
    后内存更新,下次刷新就能看到新增模型。

候选池 = audioclaw 客户端 UI 上看到的全部命名 + 常见 alias 变体。
display_name 由 _DISPLAY_MAP 维护(用户友好名,跟 audioclaw UI 命名风格一致)。

为什么不读网关 listing 端点:
  staging 网关 /v1/models 返回 404,没有标准 listing。所以只能逐个 probe。
"""
from __future__ import annotations

import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    import certifi  # noqa
    _CA = certifi.where()
except Exception:
    _CA = None


# ============== 候选 + display_name 表 ==============

# 候选 id 池 — 涵盖 audioclaw UI 看到的所有命名 + 已知 staging 命中 + alias 变体。
# 添加新 alias 不需要发版,只需 probe 命中即可暴露给前端。
CANDIDATE_MODEL_IDS: List[str] = [
    # SenseAudio 系
    'senseaudio-s2', 'senseaudio-s2-flash', 'senseaudio-s2-lite',
    'senseaudio-vl-1.0-260319',
    # DeepSeek
    'deepseek-v4-flash',
    # Kimi / Moonshot
    'kimi-k2.6',
    # Qwen
    'qwen3.6-35b-a3b', 'qwen3.6-27b',
    # MiniMax
    'minimax-m2.7',
    # GLM / 智谱
    'glm-5.1',
    # ByteDance Doubao(生产网关用完整版本号 + 连字符命名)
    'doubao-seed-2-0-pro-260215',
    # 旧 staging 别名 fallback
    'doubao-seed-2.0-pro', 'doubao-seed-2.0', 'doubao-1.6',
]

# display_name 风格跟 audioclaw 客户端 UI 一致。增加候选时加一行即可。
# (display_name, family, badge, description)
DISPLAY_MAP: Dict[str, Tuple[str, str, str, str]] = {
    'senseaudio-s2':            ('SenseAudio S2',         'senseaudio', 'S',  'SenseAudio 自家文本模型,快、稳。首席秘书默认'),
    'senseaudio-s2-flash':      ('SenseAudio S2 Flash',   'senseaudio', 'SF', 'SenseAudio S2 极速版,延迟低适合短回合'),
    'senseaudio-s2-lite':       ('SenseAudio S2 Lite',    'senseaudio', 'SL', 'SenseAudio S2 轻量版,资源消耗小'),
    'senseaudio-vl-1.0-260319': ('SenseAudio VL 1.0',     'senseaudio', 'V',  'SenseAudio 多模态(图+文)。图片相关任务用'),
    'deepseek-v4-flash':        ('DeepSeek-V4-Flash',     'deepseek',   'D',  'DeepSeek 家族,推理路径独立于 SenseAudio'),
    'kimi-k2.6':                ('Kimi-K2.6',             'moonshot',   'K',  'Moonshot Kimi,长上下文 + 中文偏好'),
    'qwen3.6-35b-a3b':          ('Qwen3.6-35B-A3B',       'alibaba',    'Q',  '通义千问 3.6 MoE 大版,代码 / 工具调用强项'),
    'qwen3.6-27b':              ('Qwen3.6-27B',           'alibaba',    'q',  '通义千问 3.6 中等规模,综合性价比'),
    'minimax-m2.7':             ('MiniMax-M2.7',          'minimax',    'M',  'MiniMax 推理模型,中文长文与情境拿捏好'),
    'glm-5.1':                  ('GLM-5.1',               'zhipu',      'G',  '智谱 GLM 5.1,逻辑 / 数学题表现稳'),
    'doubao-seed-2-0-pro-260215': ('Doubao-Seed-2.0-Pro',  'bytedance',  'B',  '字节豆包 Seed 2.0 Pro(生产)'),
    'doubao-seed-2.0-pro':      ('Doubao-Seed-2.0-Pro',   'bytedance',  'B',  '字节豆包 Seed 2.0 Pro'),
    'doubao-seed-2.0':          ('Doubao-Seed-2.0',       'bytedance',  'B',  '字节豆包 Seed 2.0'),
    'doubao-1.6':               ('Doubao-1.6',            'bytedance',  'B',  '字节豆包 1.6'),
}


# ============== Cache ==============

CACHE_TTL_SECONDS = 24 * 3600
_CACHE_FILE = Path(os.path.expanduser('~/.audioclaws/multiagentchat/cache/models.json'))


@dataclass
class _CacheData:
    timestamp: float
    valid_ids: List[str]


def _read_cache() -> Optional[_CacheData]:
    try:
        if not _CACHE_FILE.exists():
            return None
        with _CACHE_FILE.open('r', encoding='utf-8') as f:
            d = json.load(f)
        return _CacheData(timestamp=float(d.get('timestamp', 0)),
                          valid_ids=list(d.get('valid_ids') or []))
    except Exception:
        return None


def _write_cache(valid_ids: List[str]) -> None:
    try:
        _CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _CACHE_FILE.with_suffix('.tmp')
        with tmp.open('w', encoding='utf-8') as f:
            json.dump({'timestamp': time.time(), 'valid_ids': valid_ids}, f)
        tmp.replace(_CACHE_FILE)
    except Exception:
        pass  # 写 cache 失败不影响功能,下次启动重新 probe


def _is_cache_fresh(c: _CacheData) -> bool:
    return (time.time() - c.timestamp) < CACHE_TTL_SECONDS


# ============== Probe ==============


def _gateway_creds() -> Optional[Tuple[str, str]]:
    """从 ~/.audioclaws/audioclaw-llm-proxy.json 读 baseUrl + apiKey。

    没读到就返回 None — 上层会回退到 fallback 列表,不阻塞功能。
    """
    p = Path(os.path.expanduser('~/.audioclaws/audioclaw-llm-proxy.json'))
    if not p.exists():
        return None
    try:
        with p.open('r', encoding='utf-8') as f:
            d = json.load(f)
        url = (d.get('baseUrl') or '').rstrip('/')
        key = d.get('apiKey') or ''
        if url and key:
            return url, key
    except Exception:
        pass
    return None


def _probe_one(base_url: str, api_key: str, model_id: str, timeout: int = 6) -> bool:
    """对单个 model_id 发一个最小 chat/completions 请求,看是否 200。"""
    body = json.dumps({
        'model': model_id,
        'messages': [{'role': 'user', 'content': 'ping'}],
        'max_tokens': 1,
        'stream': False,
    }).encode('utf-8')
    req = urllib.request.Request(
        f'{base_url}/chat/completions',
        data=body,
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
        },
        method='POST',
    )
    ctx = ssl.create_default_context(cafile=_CA) if _CA else ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except urllib.error.HTTPError:
        return False
    except Exception:
        return False


def probe_all(timeout_per: int = 6, max_workers: int = 8) -> List[str]:
    """并发 probe 整个候选池,返回命中的 id 列表(保持 CANDIDATE_MODEL_IDS 顺序)。"""
    creds = _gateway_creds()
    if not creds:
        return []
    base_url, api_key = creds
    hits = set()
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            pool.submit(_probe_one, base_url, api_key, mid, timeout_per): mid
            for mid in CANDIDATE_MODEL_IDS
        }
        for fut in as_completed(futures):
            mid = futures[fut]
            try:
                if fut.result():
                    hits.add(mid)
            except Exception:
                pass
    # 按 CANDIDATE_MODEL_IDS 顺序输出(用于 UI 稳定排序)
    return [m for m in CANDIDATE_MODEL_IDS if m in hits]


# ============== 对外接口 ==============


_lock = threading.Lock()
_runtime_valid_ids: Optional[List[str]] = None  # 内存中的"已验证可用"清单


def get_valid_ids(fallback: List[str]) -> List[str]:
    """主接口:返回当前认为可用的 model id 列表。

    优先级:
      1. 内存中的 _runtime_valid_ids(本进程已 probe / 已读 cache)
      2. cache 文件(且未过期)
      3. fallback 参数(由 model_registry.MODELS 提供)

    第一次调用会顺手把 cache 加载到内存,并触发后台 refresh(若 cache 过期或缺失)。
    """
    global _runtime_valid_ids
    with _lock:
        if _runtime_valid_ids is not None:
            return list(_runtime_valid_ids)

        c = _read_cache()
        if c and c.valid_ids:
            _runtime_valid_ids = list(c.valid_ids)
            if not _is_cache_fresh(c):
                # 过期 → 后台异步 refresh,但当前请求先返回旧数据(不阻塞 UI)
                _kick_off_background_refresh()
            return list(_runtime_valid_ids)

        # 没 cache → 后台开始 probe,本次先 fallback
        _kick_off_background_refresh()
        return list(fallback)


def _kick_off_background_refresh() -> None:
    """启动后台 probe 线程。重复调度会被去抖(同时只有一个 probe 在跑)。"""
    if getattr(_kick_off_background_refresh, '_running', False):
        return
    _kick_off_background_refresh._running = True

    def _do():
        try:
            hits = probe_all()
            if hits:
                with _lock:
                    global _runtime_valid_ids
                    _runtime_valid_ids = list(hits)
                _write_cache(hits)
        finally:
            _kick_off_background_refresh._running = False

    threading.Thread(target=_do, daemon=True, name='model-discovery-probe').start()


def force_refresh_blocking(timeout_per: int = 6) -> List[str]:
    """同步 probe(用于 doctor / 手动测试)。"""
    hits = probe_all(timeout_per=timeout_per)
    if hits:
        with _lock:
            global _runtime_valid_ids
            _runtime_valid_ids = list(hits)
        _write_cache(hits)
    return hits


if __name__ == '__main__':
    # 自检:同步 probe + 打印结果
    print('Probing staging gateway... (一次性最多 ~6s/model × 8 并发)')
    hits = force_refresh_blocking()
    print(f'\n命中 {len(hits)}/{len(CANDIDATE_MODEL_IDS)}:')
    for mid in hits:
        info = DISPLAY_MAP.get(mid)
        if info:
            name, family, badge, desc = info
            print(f'  [{badge:>2s}] {mid:30s}  {name:24s}  ({family})')
        else:
            print(f'  [??] {mid:30s}  (no display map)')
    print(f'\nCache: {_CACHE_FILE}')

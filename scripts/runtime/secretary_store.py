"""首席秘书（群聊主持人）的配置 — 用户可定制 name / gender / personality.

存储位置：~/.audioclaws/multiagentchat/secretary.json
- 第一次启动 skill 走 onboarding 引导填写
- 持久化后 daemon 重启不再询问
- 用户可在设置面板修改

防重名：用户的 AudioClaw agent 实例如果有同名，提供识别接口，
让前端可以提示"已有同名 agent"并让用户选择。
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Optional


CONFIG_PATH = Path.home() / '.audioclaws' / 'multiagentchat' / 'secretary.json'
AVATAR_PATH = Path.home() / '.audioclaws' / 'multiagentchat' / 'secretary_avatar.png'
ALLOWED_AVATAR_TYPES = {'image/png', 'image/jpeg', 'image/jpg', 'image/webp', 'image/gif'}
MAX_AVATAR_BYTES = 5 * 1024 * 1024  # 5 MB

DEFAULT_NAME = '智清'
DEFAULT_GENDER = 'neutral'  # 'male' / 'female' / 'neutral'
DEFAULT_PERSONALITY = (
    '严谨细致、沟通温和、逻辑清晰、主动推进任务；'
    '擅长拆解复杂任务并合理分配，关注每个细节与风险点，'
    '善于在多方分歧中找到平衡点，不偏向任何一方，对最终交付物有高质量要求。'
)
# 首席秘书默认走 senseaudio-s2：风格稳定、响应快、跟 SenseAudio 品牌绑定。
# 用户切 audioclaw 全局模型时首席秘书行为也保持稳定（避免主持人风格突变）。
# 用户可在 onboarding / 设置里改成其它模型。
DEFAULT_MODEL = 'senseaudio-s2'

ROLE_DESCRIPTION = '''首席秘书是这场群聊的"项目主理人"，承担：

📋 **任务拆解** — 把用户复杂诉求分解成可执行的子任务
🎯 **任务分配** — 根据每位 agent 的专长指派合适人选
👀 **任务跟进** — 持续监督进度，识别延期与卡点
⚠️ **风险把控** — 提前发现潜在问题，主动协调
✅ **质量把控** — 对每个 agent 的产出做收口校验
📦 **最终交付** — 整理共识、组织投票、汇总最终方案'''


@dataclass
class Secretary:
    name: str
    gender: str
    personality: str
    created_at: float = 0.0
    updated_at: float = 0.0
    # 首席秘书调用 LLM 时使用的模型 ID。None / 空 = 用 audioclaw 全局当前模型。
    # 老配置文件里没这个字段也不会炸（get_secretary 读 dict 时 .get 兜底）。
    model_id: Optional[str] = None

    @property
    def full_name(self) -> str:
        return f'首席秘书-{self.name}'

    @property
    def gender_zh(self) -> str:
        return {'male': '男', 'female': '女', 'neutral': '中性'}.get(self.gender, '中性')

    @property
    def effective_model(self) -> str:
        """实际生效的 model_id：用户配过就用配的，没配就回退 DEFAULT_MODEL。"""
        return (self.model_id or '').strip() or DEFAULT_MODEL

    def to_dict(self) -> dict:
        d = asdict(self)
        d['full_name'] = self.full_name
        d['gender_zh'] = self.gender_zh
        d['effective_model'] = self.effective_model
        return d


_lock = threading.RLock()


def get_secretary() -> Optional[Secretary]:
    """读取已保存的秘书配置；未配置返回 None（前端据此触发 onboarding）。"""
    if not CONFIG_PATH.exists():
        return None
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
        return Secretary(
            name=str(data.get('name') or DEFAULT_NAME).strip(),
            gender=str(data.get('gender') or DEFAULT_GENDER),
            personality=str(data.get('personality') or DEFAULT_PERSONALITY).strip(),
            created_at=float(data.get('created_at') or 0),
            updated_at=float(data.get('updated_at') or 0),
            model_id=(data.get('model_id') or None),
        )
    except Exception:
        return None


def save_secretary(name: str, gender: str, personality: str,
                   model_id: Optional[str] = None) -> Secretary:
    name = (name or '').strip() or DEFAULT_NAME
    gender = (gender or DEFAULT_GENDER).strip().lower()
    if gender not in {'male', 'female', 'neutral'}:
        gender = DEFAULT_GENDER
    personality = (personality or '').strip() or DEFAULT_PERSONALITY
    # model_id 走 lazy 校验：调用侧一般会传 model_registry 里的合法值，
    # 这里只做"空字符串归一化为 None"。真校验留给 web_server 那层（拒收非法 ID）。
    norm_model: Optional[str] = (model_id or '').strip() or None

    with _lock:
        existing = get_secretary()
        now = time.time()
        sec = Secretary(
            name=name,
            gender=gender,
            personality=personality,
            created_at=existing.created_at if existing else now,
            updated_at=now,
            # 没显式传 model_id 时保留原值（避免 PATCH 不带 model 的接口意外清空它）
            model_id=norm_model if model_id is not None else (existing.model_id if existing else None),
        )
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(
            json.dumps(asdict(sec), ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        return sec


def detect_name_conflicts(name: str, agents: list) -> List[dict]:
    """检测用户的 AudioClaw agent 实例中有没有同名/相似名."""
    target_full = f'首席秘书-{name.strip()}'
    target_short = name.strip()
    conflicts = []
    for a in agents:
        a_name = (getattr(a, 'name', '') or '').strip()
        if not a_name:
            continue
        match = ''
        if a_name == target_full:
            match = 'exact_full'  # 完全等于"首席秘书-XX"
        elif a_name == target_short:
            match = 'exact_short'  # 完全等于"XX"
        elif target_full in a_name or a_name in target_full:
            match = 'partial'
        elif target_short and target_short in a_name:
            match = 'contains'
        if match:
            conflicts.append({
                'agent_id': getattr(a, 'id', ''),
                'agent_name': a_name,
                'match_type': match,
            })
    return conflicts


def has_custom_avatar() -> bool:
    return AVATAR_PATH.exists() and AVATAR_PATH.stat().st_size > 0


def get_avatar_path() -> Optional[Path]:
    return AVATAR_PATH if has_custom_avatar() else None


def save_avatar(data: bytes, mime_hint: str = '') -> bool:
    """保存秘书头像。data 是图片字节，mime_hint 用来粗校验类型。"""
    if not data:
        return False
    if len(data) > MAX_AVATAR_BYTES:
        raise ValueError(f'头像文件超过 {MAX_AVATAR_BYTES // 1024 // 1024} MB 上限')
    # 简单魔数嗅探（防止纯文本伪装）
    sig = data[:8]
    looks_like_image = (
        sig.startswith(b'\x89PNG')           # PNG
        or sig.startswith(b'\xff\xd8\xff')   # JPEG
        or sig.startswith(b'GIF8')           # GIF
        or sig[:4] == b'RIFF' and b'WEBP' in data[:32]  # WEBP
    )
    if not looks_like_image:
        raise ValueError('不是有效的图片文件（PNG/JPEG/GIF/WEBP）')
    with _lock:
        AVATAR_PATH.parent.mkdir(parents=True, exist_ok=True)
        AVATAR_PATH.write_bytes(data)
    return True


def remove_avatar() -> bool:
    with _lock:
        if AVATAR_PATH.exists():
            AVATAR_PATH.unlink()
            return True
    return False


def get_role_description() -> str:
    return ROLE_DESCRIPTION


def get_default_personality() -> str:
    return DEFAULT_PERSONALITY


def get_default_name() -> str:
    return DEFAULT_NAME

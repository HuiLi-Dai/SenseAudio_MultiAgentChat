"""读取 AudioClaw 的用户称呼信息。

优先读 ~/.audioclaws/workspace/USER.md 的 'What to call them' 字段
回退顺序：
  1. 'What to call them' 字段
  2. 'Name' 字段
  3. $USER 环境变量
  4. 'User' 兜底
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


USER_MD_PATH = Path.home() / '.audioclaws' / 'workspace' / 'USER.md'


@dataclass
class UserInfo:
    nickname: str          # 用于群聊里 @user 显示，如"大爹"
    real_name: str         # 真名（如有）
    timezone: str
    pronouns: str
    notes: str
    source: str            # 'user_md' / 'env' / 'fallback'

    def to_dict(self) -> dict:
        return {
            'nickname': self.nickname,
            'real_name': self.real_name,
            'timezone': self.timezone,
            'pronouns': self.pronouns,
            'notes': self.notes,
            'source': self.source,
        }


def _parse_field(text: str, field: str) -> str:
    """匹配 '- **Field:** value' 形式。

    注意：不能用 \\s* 因为会跨行；必须用 [ \\t]* 限定空格/tab。
    """
    pattern = rf'\*\*{re.escape(field)}:\*\*[ \t]*([^\n]*)'
    m = re.search(pattern, text, re.IGNORECASE)
    if m:
        v = m.group(1).strip()
        if not v:
            return ''
        # 去掉占位 _(optional)_
        if v.startswith('_(') and v.endswith(')_'):
            return ''
        return v
    return ''


def get_user_info() -> UserInfo:
    if USER_MD_PATH.exists():
        text = USER_MD_PATH.read_text(encoding='utf-8', errors='ignore')
        what_to_call = _parse_field(text, 'What to call them')
        name = _parse_field(text, 'Name')
        timezone = _parse_field(text, 'Timezone')
        pronouns = _parse_field(text, 'Pronouns')
        notes = _parse_field(text, 'Notes')
        nickname = what_to_call or name or os.environ.get('USER', 'User')
        return UserInfo(
            nickname=nickname,
            real_name=name,
            timezone=timezone,
            pronouns=pronouns,
            notes=notes,
            source='user_md',
        )
    return UserInfo(
        nickname=os.environ.get('USER', 'User'),
        real_name='',
        timezone='',
        pronouns='',
        notes='',
        source='env' if os.environ.get('USER') else 'fallback',
    )


if __name__ == '__main__':
    info = get_user_info()
    print(f'Nickname: {info.nickname}')
    print(f'Source:   {info.source}')
    print(f'Real:     {info.real_name}')
    print(f'TZ:       {info.timezone}')

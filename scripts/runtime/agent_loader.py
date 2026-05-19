"""加载用户的 AudioClaw agent 实例。

Agent 实例存放在 ~/.audioclaws/agents/<id>/
每个实例的人设字段：
  IDENTITY.md - 名字、风格、分类、头像引用
  SOUL.md     - 人格描述（核心，群聊里 agent 的"灵魂"）
  USER.md     - 该 agent 对用户的认知（一般留空，群聊里我们用 group-level USER.md）

不同 agent 实例可能由不同 role 派生，但实例本身存的是当前 SOUL/IDENTITY。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Optional


AUDIOCLAW_AGENTS_DIR = Path.home() / '.audioclaws' / 'agents'


@dataclass
class AgentInstance:
    id: str
    name: str
    vibe: str
    category: str
    avatar_filename: Optional[str]
    avatar_path: Optional[str]   # 绝对路径
    identity_md: str
    soul_md: str
    workspace_dir: Optional[str]  # ~/.audioclaws/workspace-agent-<id> 或类似

    def to_dict(self) -> dict:
        d = asdict(self)
        # 截断长字段，列表用
        d['identity_excerpt'] = (self.identity_md[:200] + '...') if len(self.identity_md) > 200 else self.identity_md
        d['soul_excerpt'] = (self.soul_md[:300] + '...') if len(self.soul_md) > 300 else self.soul_md
        return d


def _parse_identity_md(text: str) -> dict:
    """从 IDENTITY.md 解析关键字段。

    兼容两种 markdown 格式：
      - Name: 小十         （纯文本）
      - **Name:** 小十     （加粗，audioclaw 主 agent 用这种）
      * Name: xxx          （星号列表）
    """
    result = {'name': '', 'vibe': '', 'category': '', 'avatar': '', 'creature': ''}
    # 关键：用行级匹配避免 \s* 跨行；值取冒号到行尾的部分
    # 支持的格式：'- Name: x'、'- **Name:** x'、'- **Name**: x'、'* Name : x' 等
    pattern_tpl = r'^[ \t]*[-*][ \t]*\**[ \t]*{key}[ \t]*\**[ \t]*:[ \t]*\**[ \t]*([^\n]*)$'
    for key in result.keys():
        m = re.search(pattern_tpl.format(key=re.escape(key)), text, re.IGNORECASE | re.MULTILINE)
        if not m:
            continue
        v = m.group(1).strip()
        # 去掉尾部的 ** 和首尾空白
        v = re.sub(r'\*+$', '', v).strip()
        # 占位符（如 "_(optional)_"）当作空
        if v.startswith('_(') and v.endswith(')_'):
            v = ''
        # `---` 这种 markdown 分隔符当作空
        if re.fullmatch(r'-{3,}|={3,}', v):
            v = ''
        result[key] = v
    # vibe 留空时回退到 creature（main agent 把简介写在 creature 字段里）
    if not result.get('vibe') and result.get('creature'):
        result['vibe'] = result['creature']
    return result


def _find_avatar_in_dir(agent_dir: Path, hint_filename: Optional[str] = None) -> Optional[str]:
    """在 agent 工作目录里找头像文件。

    优先用 IDENTITY.md 里的 hint_filename；
    没有则扫描该目录下所有 PNG/JPG，挑第一个返回（audioclaw 实际就这么放头像）。
    """
    if hint_filename:
        p = agent_dir / hint_filename
        if p.exists():
            return str(p)
    # fallback：扫常见图片格式
    for ext in ('*.png', '*.jpg', '*.jpeg', '*.webp', '*.svg'):
        for p in agent_dir.glob(ext):
            if p.is_file():
                return str(p)
    return None


def _find_agent_dir(agent_root: Path) -> Optional[Path]:
    """AudioClaw 的人设实际存在 workspace 目录里，不在 agents 目录下。

    映射规则：
      ~/.audioclaws/agents/main/         → ~/.audioclaws/workspace/
      ~/.audioclaws/agents/agent-XXXX/   → ~/.audioclaws/workspace-agent-XXXX/

    如果 agent_root 直接含 IDENTITY.md（兼容自定义 agent），也认。
    """
    # 直接含 IDENTITY.md 的情况
    if (agent_root / 'IDENTITY.md').exists():
        return agent_root
    # main → workspace/
    if agent_root.name == 'main':
        ws = agent_root.parent.parent / 'workspace'
        if (ws / 'IDENTITY.md').exists():
            return ws
    # agent-XXXX → workspace-agent-XXXX/
    if agent_root.name.startswith('agent-'):
        ws = agent_root.parent.parent / f'workspace-{agent_root.name}'
        if (ws / 'IDENTITY.md').exists():
            return ws
    # 兜底：扫子目录
    for child in agent_root.iterdir():
        if child.is_dir() and (child / 'IDENTITY.md').exists():
            return child
    return None


def _find_workspace_for_agent(agent_id: str) -> Optional[str]:
    """根据 agent id 反查 workspace 目录。"""
    home = Path.home()
    candidates = [
        home / '.audioclaws' / f'workspace-agent-{agent_id}',
        home / '.audioclaws' / 'workspace' if agent_id == 'main' else None,
    ]
    for c in candidates:
        if c and c.exists():
            return str(c)
    return None


def list_agent_instances() -> List[AgentInstance]:
    """列出当前用户的所有可用 AudioClaw agent 实例。"""
    if not AUDIOCLAW_AGENTS_DIR.exists():
        return []

    results: List[AgentInstance] = []
    for agent_root in sorted(AUDIOCLAW_AGENTS_DIR.iterdir()):
        if not agent_root.is_dir():
            continue
        agent_id = agent_root.name
        agent_dir = _find_agent_dir(agent_root)
        if agent_dir is None:
            # 没有 IDENTITY.md 的实例跳过（可能损坏或非标准）
            continue
        identity_text = (agent_dir / 'IDENTITY.md').read_text(encoding='utf-8', errors='ignore')
        soul_text = ''
        soul_path = agent_dir / 'SOUL.md'
        if soul_path.exists():
            soul_text = soul_path.read_text(encoding='utf-8', errors='ignore')

        meta = _parse_identity_md(identity_text)
        avatar_path = _find_avatar_in_dir(agent_dir, meta.get('avatar'))

        # main agent 且 IDENTITY.md 是空模板(name/vibe/creature 都解析不出) → fallback 到 AudioClaw 客户端的默认显示
        # (audioclaw 客户端"AudioClaw / 随时随地，帮您高效干活"是写在 app i18n 里, ~/.audioclaws/ 配置文件里没有)
        is_empty_template = (agent_id == 'main' and not meta.get('name') and not meta.get('vibe') and not meta.get('creature'))
        if is_empty_template:
            display_name = 'AudioClaw'
            display_vibe = '随时随地，帮您高效干活'
            display_identity_md = '- **Name:** AudioClaw\n- **Vibe:** 随时随地，帮您高效干活\n'
        else:
            display_name = meta.get('name') or agent_id
            display_vibe = meta.get('vibe', '')
            display_identity_md = identity_text

        results.append(AgentInstance(
            id=agent_id,
            name=display_name,
            vibe=display_vibe,
            category=meta.get('category', ''),
            avatar_filename=Path(avatar_path).name if avatar_path else None,
            avatar_path=avatar_path,
            identity_md=display_identity_md,
            soul_md=soul_text,
            workspace_dir=_find_workspace_for_agent(agent_id),
        ))
    return results


def get_agent_instance(agent_id: str) -> Optional[AgentInstance]:
    for a in list_agent_instances():
        if a.id == agent_id:
            return a
    return None


if __name__ == '__main__':
    agents = list_agent_instances()
    print(f'Found {len(agents)} agent instances:')
    for a in agents:
        print(f'  - {a.id}: name="{a.name}" vibe="{a.vibe[:50]}" category={a.category}')

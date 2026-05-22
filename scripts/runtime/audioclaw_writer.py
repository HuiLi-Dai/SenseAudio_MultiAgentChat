"""audioclaw catalog 浏览 + agent 实例化协议封装。

反向工程出的协议（2026-05-17 探得，2026-05-22 更新应用名为 sowork）：
- catalog: /Applications/商汤输入法sowork.app/Contents/Resources/roles/<role_id>/
  含 IDENTITY.md / SOUL.md / USER.md / TOOLS.md / AGENTS.md / HEARTBEAT.md / <slug>.png
- registry: ~/.audioclaws/openclaw.json → agents.list[]
- 实例化 5 步：
  1) cp -R roles/<role_id>/ → ~/.audioclaws/workspace-<new_id>/
  2) touch workspace-<new_id>/MEMORY.md
  3) mkdir ~/.audioclaws/agents/<new_id>/agent
  4) 原子追加 registry agents.list 一个 entry
  5) 客户端 fs watch / 定时 reload，无需重启即可识别

audioclaw 客户端的 HTTP API（/api/agent/add 等）需要 renderer 进程身份，外部调用拒绝（403/404），
所以走文件系统协议绕过。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Optional


def _find_windows_audioclaw_home() -> Optional[Path]:
    """Windows 上查找 AudioClaw 安装目录。支持多种安装位置和名称。"""
    if sys.platform != 'win32':
        return None

    # 常见的安装位置
    program_files = [
        Path('C:/Program Files/audioclaw'),
        Path('C:/Program Files (x86)/audioclaw'),
        Path('C:/Program Files/商汤输入法sowork'),
        Path('C:/Program Files (x86)/商汤输入法sowork'),
    ]

    # 检查环境变量
    env_path = os.environ.get('AUDIOCLAW_HOME')
    if env_path:
        p = Path(env_path)
        if p.exists():
            return p

    # 检查已知路径
    for p in program_files:
        if p.exists():
            return p

    return None


def _get_catalog_candidates() -> list:
    """获取所有可能的 catalog 候选路径，跨平台兼容。"""
    candidates = []

    # macOS
    candidates.append(Path('/Applications/商汤输入法sowork.app/Contents/Resources/roles'))

    # Windows
    if sys.platform == 'win32':
        win_home = _find_windows_audioclaw_home()
        if win_home:
            candidates.append(win_home / 'resources' / 'roles')

    return candidates


CATALOG_CANDIDATES = _get_catalog_candidates()
AUDIOCLAW_HOME = Path.home() / '.audioclaws'
REGISTRY_PATH = AUDIOCLAW_HOME / 'openclaw.json'


@dataclass
class RoleTemplate:
    role_id: str
    name: str
    vibe: str
    category: str
    avatar_filename: Optional[str]
    avatar_path: Optional[str]

    def to_dict(self) -> dict:
        return asdict(self)


def _find_catalog_dir() -> Optional[Path]:
    for c in CATALOG_CANDIDATES:
        if c.exists() and c.is_dir():
            return c
    return None


def _parse_role_identity(text: str) -> dict:
    """跟 agent_loader._parse_identity_md 同款语法，但只抽 Name/Vibe/Category/Avatar。"""
    result = {'name': '', 'vibe': '', 'category': '', 'avatar': ''}
    pattern_tpl = r'^[ \t]*[-*][ \t]*\**[ \t]*{key}[ \t]*\**[ \t]*:[ \t]*\**[ \t]*([^\n]*)$'
    for key in result.keys():
        m = re.search(pattern_tpl.format(key=re.escape(key)), text, re.IGNORECASE | re.MULTILINE)
        if not m:
            continue
        v = m.group(1).strip()
        v = re.sub(r'\*+$', '', v).strip()
        result[key] = v
    return result


def is_catalog_available() -> bool:
    return _find_catalog_dir() is not None and REGISTRY_PATH.exists()


def list_role_catalog() -> List[RoleTemplate]:
    """枚举 audioclaw 内置 catalog（macOS 上 ~212 个）。catalog 不存在时返回空。"""
    base = _find_catalog_dir()
    if not base:
        return []
    results: List[RoleTemplate] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir():
            continue
        identity_path = child / 'IDENTITY.md'
        if not identity_path.exists():
            continue
        meta = _parse_role_identity(identity_path.read_text(encoding='utf-8', errors='ignore'))
        avatar_filename = meta.get('avatar') or f'{child.name}.png'
        avatar_path = child / avatar_filename
        results.append(RoleTemplate(
            role_id=child.name,
            name=meta.get('name', child.name),
            vibe=meta.get('vibe', ''),
            category=meta.get('category', ''),
            avatar_filename=avatar_filename if avatar_path.exists() else None,
            avatar_path=str(avatar_path) if avatar_path.exists() else None,
        ))
    return results


def get_role_template(role_id: str) -> Optional[RoleTemplate]:
    for r in list_role_catalog():
        if r.role_id == role_id:
            return r
    return None


def _load_registry() -> dict:
    with REGISTRY_PATH.open('r', encoding='utf-8') as f:
        return json.load(f)


def _save_registry_atomic(data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(AUDIOCLAW_HOME), prefix='.openclaw.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, str(REGISTRY_PATH))
    except Exception:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except Exception:
                pass
        raise


def instantiate_agent(role_id: str, display_name: Optional[str] = None) -> dict:
    """按反向工程协议把 catalog 模板实例化为用户的 agent。

    Returns: {'agent_id', 'name', 'workspace', 'agent_dir'}
    Raises: FileNotFoundError(catalog/role/registry 不存在) / IOError(写入失败)
    """
    base = _find_catalog_dir()
    if not base:
        raise FileNotFoundError('audioclaw catalog 目录不存在(可能不是 macOS / audioclaw 未安装)')
    role_dir = base / role_id
    if not role_dir.exists() or not role_dir.is_dir():
        raise FileNotFoundError(f'role 模板 {role_id!r} 不存在于 catalog')
    if not REGISTRY_PATH.exists():
        raise FileNotFoundError(f'audioclaw registry 不存在: {REGISTRY_PATH}')

    registry = _load_registry()
    existing_ids = {e.get('id') for e in registry.get('agents', {}).get('list', [])}
    new_id = ''
    for _ in range(64):
        cand = f'agent-{secrets.token_hex(4)}'
        if cand not in existing_ids:
            new_id = cand
            break
    if not new_id:
        raise IOError('无法生成唯一 agent_id (registry 已满?)')

    workspace = AUDIOCLAW_HOME / f'workspace-{new_id}'
    agent_dir = AUDIOCLAW_HOME / 'agents' / new_id / 'agent'

    if not display_name:
        meta = _parse_role_identity((role_dir / 'IDENTITY.md').read_text(encoding='utf-8', errors='ignore'))
        display_name = meta.get('name') or role_id

    rollback_paths: List[Path] = []
    try:
        # 1) cp -R 模板到 workspace
        shutil.copytree(role_dir, workspace)
        rollback_paths.append(workspace)
        # 2) 写空 MEMORY.md
        (workspace / 'MEMORY.md').touch()
        # 3) mkdir agentDir 占位
        agent_dir.mkdir(parents=True, exist_ok=True)
        rollback_paths.append(AUDIOCLAW_HOME / 'agents' / new_id)
        # 4) 原子追加 registry
        registry.setdefault('agents', {}).setdefault('list', []).append({
            'id': new_id,
            'name': display_name,
            'workspace': str(workspace),
            'agentDir': str(agent_dir),
        })
        _save_registry_atomic(registry)
        # 触发 AudioClaw fs watch：修改 registry mtime，让 AudioClaw 自动刷新 sidebar
        now = time.time()
        os.utime(REGISTRY_PATH, (now, now))
    except Exception:
        for p in rollback_paths:
            try:
                if p.exists():
                    shutil.rmtree(p, ignore_errors=True)
            except Exception:
                pass
        raise

    return {
        'agent_id': new_id,
        'name': display_name,
        'workspace': str(workspace),
        'agent_dir': str(agent_dir),
    }


if __name__ == '__main__':
    if not is_catalog_available():
        print('catalog 不可用(audioclaw 未安装或 registry 不存在)')
    else:
        cat = list_role_catalog()
        print(f'catalog: {len(cat)} roles')
        for r in cat[:5]:
            print(f'  {r.role_id:40s} | {r.name} | category={r.category}')

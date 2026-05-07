#!/usr/bin/env python3
"""SenseAudio MultiAgentChat — CLI 入口

用法：
  bash run.sh doctor                   # 自检
  bash run.sh serve [--port N]         # 启动 Web 服务（前台）
  bash run.sh agents                   # 列出可用 agent 实例
  bash run.sh user                     # 显示当前用户信息

通常不直接调 serve，而是通过 bash run_daemon.sh start 后台启动。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = SKILL_ROOT / 'logs'
PORT_FILE = LOG_DIR / 'web.port'


def doctor(_: argparse.Namespace) -> None:
    from runtime.agent_loader import list_agent_instances
    from runtime.bridge_discovery import discover_endpoint
    from runtime.openclaw_bridge import is_openclaw_available, _find_openclaw_bin
    from runtime.user_info import get_user_info

    results = []

    if sys.version_info >= (3, 9):
        results.append(('PASS', 'python.version', f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}'))
    else:
        results.append(('FAIL', 'python.version', f'需 Python 3.9+，当前 {sys.version_info.major}.{sys.version_info.minor}'))

    for fname in ['SKILL.md', 'skill.yaml', 'tool.json', 'requirements.txt', 'install.sh', 'run.sh', 'run_daemon.sh']:
        p = SKILL_ROOT / fname
        results.append(('PASS' if p.exists() else 'FAIL', f'file.{fname}', 'OK' if p.exists() else '缺失'))

    try:
        import yaml  # noqa: F401
        results.append(('PASS', 'dep.yaml', 'OK'))
    except ImportError as e:
        results.append(('FAIL', 'dep.yaml', f'未安装: {e}'))

    agents = list_agent_instances()
    results.append((
        'PASS' if agents else 'WARN',
        'audioclaw.agents',
        f'发现 {len(agents)} 个 agent 实例' + ('' if agents else '，请先在 AudioClaw 创建 agent'),
    ))

    user_info = get_user_info()
    results.append((
        'PASS', 'user.identity',
        f'昵称={user_info.nickname} (来源={user_info.source})',
    ))

    ep = discover_endpoint()
    if ep:
        results.append(('PASS', 'llm.endpoint', f'{ep.source} | {ep.model} | key={ep.masked_key()}'))
    else:
        results.append(('FAIL', 'llm.endpoint', '未发现可用 LLM endpoint'))

    if is_openclaw_available():
        results.append(('PASS', 'openclaw.cli', f'available at {_find_openclaw_bin()}'))
    else:
        results.append(('WARN', 'openclaw.cli', '未找到 openclaw CLI（执行模式将不可用，讨论模式不受影响）'))

    static_ui = SKILL_ROOT / 'scripts' / 'runtime' / 'static_ui'
    for fname in ['index.html', 'style.css', 'app.js']:
        p = static_ui / fname
        results.append(('PASS' if p.exists() else 'FAIL', f'ui.{fname}', 'OK' if p.exists() else '缺失'))

    print(json.dumps(
        [{'status': s, 'name': n, 'detail': d} for s, n, d in results],
        ensure_ascii=False, indent=2,
    ))


def serve(args: argparse.Namespace) -> None:
    """前台启动 Web 服务（供 daemon 调用）。"""
    from runtime.web_server import serve as ws_serve
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    port = args.port or 0
    server, actual_port = ws_serve(port=port)
    PORT_FILE.write_text(str(actual_port), encoding='utf-8')
    url = f'http://127.0.0.1:{actual_port}'
    print(f'[serve] 已启动: {url}')
    print(f'[serve] 端口写入: {PORT_FILE}')
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('[serve] 收到中断，退出')
    finally:
        try:
            PORT_FILE.unlink(missing_ok=True)
        except Exception:
            pass


def agents_cmd(_: argparse.Namespace) -> None:
    from runtime.agent_loader import list_agent_instances
    agents = list_agent_instances()
    print(json.dumps([
        {
            'id': a.id, 'name': a.name, 'vibe': a.vibe[:80],
            'category': a.category, 'has_avatar': bool(a.avatar_path),
        }
        for a in agents
    ], ensure_ascii=False, indent=2))


def user_cmd(_: argparse.Namespace) -> None:
    from runtime.user_info import get_user_info
    print(json.dumps(get_user_info().to_dict(), ensure_ascii=False, indent=2))


def reset(args: argparse.Namespace) -> None:
    """清空所有群聊数据。"""
    import shutil
    root = Path.home() / '.audioclaws' / 'multiagentchat'
    if not root.exists():
        print('无数据可清理')
        return
    if not args.yes:
        ans = input(f'确定要删除 {root} 下所有群聊数据? [y/N] ').strip().lower()
        if ans != 'y':
            print('已取消')
            return
    shutil.rmtree(root, ignore_errors=True)
    print(f'已清空: {root}')


def main() -> None:
    p = argparse.ArgumentParser(prog='agent_chat', description='SenseAudio MultiAgentChat')
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('doctor', help='自检').set_defaults(fn=doctor)
    ps = sub.add_parser('serve', help='启动 Web 服务（前台）')
    ps.add_argument('--port', type=int, default=0, help='端口（0=OS 自动分配）')
    ps.set_defaults(fn=serve)
    sub.add_parser('agents', help='列出可用 agent 实例').set_defaults(fn=agents_cmd)
    sub.add_parser('user', help='显示当前用户信息').set_defaults(fn=user_cmd)
    pr = sub.add_parser('reset', help='清空所有群聊数据')
    pr.add_argument('--yes', action='store_true', help='跳过确认')
    pr.set_defaults(fn=reset)

    args = p.parse_args()
    args.fn(args)


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()

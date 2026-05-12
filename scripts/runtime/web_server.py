"""HTTP + SSE 服务器：

REST API:
  GET  /api/agents                         - 列出可用 agent 实例
  GET  /api/user                           - 当前用户信息
  GET  /api/chats                          - 所有群聊
  POST /api/chats                          - 新建群聊 {name, member_ids[], initial_topic}
  GET  /api/chats/<id>                     - 群聊详情
  GET  /api/chats/<id>/messages            - 历史消息
  POST /api/chats/<id>/messages            - 发用户消息 {text, attachments?}
  POST /api/chats/<id>/vote                - 用户主动发起投票
  POST /api/chats/<id>/force_close         - 用户强制收口
  POST /api/chats/<id>/overturn            - 用户推翻投票
  POST /api/chats/<id>/invite              - 邀请新 agent {agent_id}
  POST /api/chats/<id>/kick                - 踢出 agent {agent_id}
  POST /api/chats/<id>/archive             - 归档最终结论
  POST /api/chats/<id>/disband             - 解散群聊
  GET  /api/chats/<id>/avatar/<agent_id>   - agent 头像（图片）
  GET  /api/health                         - 健康检查
  GET  /api/endpoint                       - 当前 LLM endpoint 信息

SSE:
  GET  /api/events                         - 全局事件流（所有群聊）

静态:
  GET  /                                   - 首页
  GET  /<path>                             - static_ui/ 下的静态文件
"""
from __future__ import annotations

import base64
import http.server
import json
import mimetypes
import socket
import socketserver
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse, parse_qs

from .agent_loader import AgentInstance, list_agent_instances
from .bridge_discovery import discover_endpoint
from .chat_session import (
    ChatEvent, EventBus, get_or_create_session, stop_session,
)
from .chat_store import (
    ChatMember, ChatMeta, ChatMessage,
    create_chat, delete_chat, get_chat,
    list_chats, list_messages, set_member_model, update_chat,
)
from .discussion_roles import (
    assign_discussion_roles, role_to_public_dict,
)
from .model_registry import (
    DEFAULT_MODERATOR_MODEL, list_models, assign_models_round_robin,
    get_model, is_known as is_known_model,
)
from .secretary_store import (
    detect_name_conflicts, get_default_name, get_default_personality,
    get_role_description, get_secretary, save_secretary,
    get_avatar_path as get_secretary_avatar_path,
    has_custom_avatar as secretary_has_custom_avatar,
    remove_avatar as remove_secretary_avatar,
    save_avatar as save_secretary_avatar,
)
from .user_info import get_user_info


STATIC_ROOT = Path(__file__).resolve().parent / 'static_ui'

_bus = EventBus()


def _json_response(handler: http.server.BaseHTTPRequestHandler, code: int, obj):
    body = json.dumps(obj, ensure_ascii=False, default=_json_default).encode('utf-8')
    handler.send_response(code)
    handler.send_header('Content-Type', 'application/json; charset=utf-8')
    handler.send_header('Content-Length', str(len(body)))
    handler.send_header('Cache-Control', 'no-store')
    handler.end_headers()
    handler.wfile.write(body)


def _json_default(o):
    if hasattr(o, '__dict__'):
        return o.__dict__
    return str(o)


def _read_json_body(handler: http.server.BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get('Content-Length', '0') or '0')
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    try:
        return json.loads(raw.decode('utf-8'))
    except Exception:
        return {}


def _serve_static(handler: http.server.BaseHTTPRequestHandler, rel: str):
    if rel in ('', '/'):
        rel = 'index.html'
    rel = rel.lstrip('/')
    p = STATIC_ROOT / rel
    # 防穿越
    try:
        p.resolve().relative_to(STATIC_ROOT.resolve())
    except Exception:
        handler.send_response(404)
        handler.end_headers()
        return
    if not p.exists() or not p.is_file():
        handler.send_response(404)
        handler.end_headers()
        return
    mime, _ = mimetypes.guess_type(p.name)
    mime = mime or 'application/octet-stream'
    data = p.read_bytes()
    handler.send_response(200)
    handler.send_header('Content-Type', f'{mime}; charset=utf-8' if mime.startswith('text') else mime)
    handler.send_header('Content-Length', str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def _agent_to_public_dict(a: AgentInstance) -> dict:
    return {
        'id': a.id,
        'name': a.name,
        'vibe': a.vibe,
        'category': a.category,
        'has_avatar': a.avatar_path is not None,
        'identity_excerpt': a.to_dict().get('identity_excerpt', ''),
        'soul_excerpt': a.to_dict().get('soul_excerpt', ''),
    }


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = 'MultiAgentChat/1.0'

    def log_message(self, format, *args):
        # 静默
        return

    def do_GET(self):  # noqa: N802
        url = urlparse(self.path)
        path = url.path
        try:
            if path == '/api/health':
                _json_response(self, 200, {'ok': True, 'subscribers': _bus.subscriber_count()})
                return
            if path == '/api/endpoint':
                ep = discover_endpoint()
                if ep:
                    _json_response(self, 200, {
                        'ok': True,
                        'source': ep.source,
                        'base_url': ep.base_url,
                        'model': ep.model,
                        'masked_key': ep.masked_key(),
                    })
                else:
                    _json_response(self, 200, {
                        'ok': False,
                        'reason': 'no endpoint discovered',
                    })
                return
            if path == '/api/agents':
                agents = [_agent_to_public_dict(a) for a in list_agent_instances()]
                _json_response(self, 200, {'agents': agents})
                return
            if path == '/api/models':
                # 给前端列出可选模型 + 默认首席秘书模型 + 自动分配的轮询顺序参考。
                # list_models() 动态读 model_discovery 的 cache(后台 probe staging
                # 网关得来),首次启动 cache miss 时回退到硬编码 fallback 列表。
                _json_response(self, 200, {
                    'models': [
                        {
                            'id': m.id, 'name': m.name, 'family': m.family,
                            'badge': m.badge, 'description': m.description,
                        } for m in list_models()
                    ],
                    'default_moderator_model': DEFAULT_MODERATOR_MODEL,
                })
                return
            if path == '/api/user':
                _json_response(self, 200, get_user_info().to_dict())
                return
            if path == '/api/secretary':
                sec = get_secretary()
                _json_response(self, 200, {
                    'configured': sec is not None,
                    'secretary': sec.to_dict() if sec else None,
                    'has_custom_avatar': secretary_has_custom_avatar(),
                    'role_description': get_role_description(),
                    'default_name': get_default_name(),
                    'default_personality': get_default_personality(),
                })
                return
            if path == '/api/secretary/avatar':
                ap = get_secretary_avatar_path()
                if ap and ap.exists():
                    mime, _ = mimetypes.guess_type(ap.name)
                    data = ap.read_bytes()
                    self.send_response(200)
                    self.send_header('Content-Type', mime or 'image/png')
                    self.send_header('Content-Length', str(len(data)))
                    self.send_header('Cache-Control', 'no-cache')
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_response(404)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                return
            if path == '/api/secretary/check':
                # GET /api/secretary/check?name=xxx 检测重名
                qs = parse_qs(url.query or '')
                name = (qs.get('name') or [''])[0].strip()
                conflicts = detect_name_conflicts(name, list_agent_instances()) if name else []
                _json_response(self, 200, {'name': name, 'conflicts': conflicts})
                return
            if path == '/api/chats':
                chats = [self._chat_to_dict(c) for c in list_chats()]
                _json_response(self, 200, {'chats': chats})
                return
            if path.startswith('/api/chats/'):
                parts = path[len('/api/chats/'):].split('/')
                chat_id = parts[0]
                if len(parts) == 1:
                    chat = get_chat(chat_id)
                    if not chat:
                        _json_response(self, 404, {'error': 'not found'})
                        return
                    _json_response(self, 200, self._chat_to_dict(chat))
                    return
                if len(parts) == 2 and parts[1] == 'messages':
                    msgs = [self._msg_to_dict(m) for m in list_messages(chat_id)]
                    _json_response(self, 200, {'messages': msgs})
                    return
                if len(parts) == 3 and parts[1] == 'avatar':
                    self._serve_avatar(parts[2])
                    return
            if path == '/api/events':
                self._serve_sse()
                return

            # 静态
            _serve_static(self, path)
        except BrokenPipeError:
            return
        except Exception as e:
            try:
                _json_response(self, 500, {'error': str(e)})
            except Exception:
                pass

    def do_POST(self):  # noqa: N802
        url = urlparse(self.path)
        path = url.path
        try:
            if path == '/api/secretary':
                body = _read_json_body(self)
                # model_id 校验：键不在 body 里 → 不动；在但是非法值 → 拒收
                raw_model = body.get('model_id') if 'model_id' in body else None
                if raw_model is not None:
                    raw_model = str(raw_model).strip()
                    if raw_model and not is_known_model(raw_model):
                        _json_response(self, 400, {'error': f'未知模型: {raw_model}'})
                        return
                sec = save_secretary(
                    name=body.get('name', ''),
                    gender=body.get('gender', 'neutral'),
                    personality=body.get('personality', ''),
                    model_id=raw_model,
                )
                _json_response(self, 200, {'secretary': sec.to_dict()})
                return

            if path == '/api/secretary/avatar':
                # 接收 dataURL（前端 FileReader.readAsDataURL）形式：{data_url: "data:image/png;base64,...."}
                body = _read_json_body(self)
                durl = body.get('data_url', '')
                if not durl.startswith('data:'):
                    _json_response(self, 400, {'error': 'data_url required'})
                    return
                try:
                    header, b64 = durl.split(',', 1)
                    raw = base64.b64decode(b64)
                except Exception as e:
                    _json_response(self, 400, {'error': f'invalid data_url: {e}'})
                    return
                try:
                    save_secretary_avatar(raw)
                except ValueError as ve:
                    _json_response(self, 400, {'error': str(ve)})
                    return
                _json_response(self, 200, {'ok': True})
                return

            if path == '/api/secretary/avatar/delete':
                remove_secretary_avatar()
                _json_response(self, 200, {'ok': True})
                return

            if path == '/api/chats':
                # 强制要求先完成 onboarding
                if get_secretary() is None:
                    _json_response(self, 409, {'error': 'secretary_not_configured'})
                    return
                body = _read_json_body(self)
                name = body.get('name', '')
                member_ids = body.get('member_ids', [])
                initial_topic = body.get('initial_topic', '')
                # 用户在创建群聊时为每个专家指定的 model（{agent_id: model_id}）。
                # 缺省字段 / 空 / 'auto' → 走自动分配；显式 model_id → 用户手动指定
                member_models: dict = body.get('member_models') or {}
                auto_assign: bool = bool(body.get('auto_assign_models', True))
                # v1.6.1 讨论模式三选一:'quick' / 'discuss' / 'roast'(默认 quick)
                discussion_mode: str = (body.get('discussion_mode') or 'quick')
                if discussion_mode not in ('quick', 'discuss', 'roast'):
                    discussion_mode = 'quick'
                if not member_ids:
                    _json_response(self, 400, {'error': '至少需要一个 agent'})
                    return
                # 必带首席秘书
                from .moderator import build_moderator_member, MODERATOR_ID
                all_agents = {a.id: a for a in list_agent_instances()}
                members = [build_moderator_member()]
                # 为专家们决定模型:逐个 agent 走"显式指定 > 自动分配 > 不指定"
                # 自动分配走 round-robin,保证家族多样性
                expert_ids = [aid for aid in member_ids
                              if aid in all_agents and aid != MODERATOR_ID]
                auto_pool: list = []
                if auto_assign:
                    auto_pool = assign_models_round_robin(
                        len(expert_ids),
                        exclude_first_family='senseaudio',  # 首席秘书已经是 senseaudio,第一个专家避开同家族
                    )
                # 对抗角色按群规模随机分配 1-3 个 challenger / data_skeptic / outlier
                role_pool = assign_discussion_roles(len(expert_ids))
                for idx, aid in enumerate(expert_ids):
                    explicit = member_models.get(aid)
                    if explicit:
                        explicit = str(explicit).strip()
                        if explicit.lower() in ('', 'auto'):
                            explicit = ''
                    chosen: Optional[str]
                    if explicit:
                        if not is_known_model(explicit):
                            _json_response(self, 400,
                                           {'error': f'未知模型: {explicit} (agent={aid})'})
                            return
                        chosen = explicit
                    elif auto_assign and idx < len(auto_pool):
                        chosen = auto_pool[idx]
                    else:
                        chosen = None  # 跟着 audioclaw 全局走
                    members.append(ChatMember(
                        agent_id=aid,
                        name=all_agents[aid].name,
                        avatar_filename=all_agents[aid].avatar_filename,
                        model_override=chosen,
                        discussion_role=role_pool[idx] if idx < len(role_pool) else None,
                    ))
                if len(members) < 2:
                    _json_response(self, 400, {'error': '没有有效 agent'})
                    return
                chat = create_chat(name=name, members=members, initial_topic=initial_topic,
                                   discussion_mode=discussion_mode)
                # 如果有初始话题，立即作为用户消息发出
                if initial_topic.strip():
                    runner = get_or_create_session(chat.id, _bus)
                    runner.submit_user_message(initial_topic)
                _json_response(self, 200, self._chat_to_dict(chat))
                return

            if path.startswith('/api/chats/'):
                parts = path[len('/api/chats/'):].split('/')
                chat_id = parts[0]
                action = parts[1] if len(parts) > 1 else ''
                body = _read_json_body(self)

                # 三段路径：/api/chats/<id>/members/<agent_id>/model — 改单个成员的模型
                if (len(parts) == 4 and parts[1] == 'members'
                        and parts[3] == 'model'):
                    agent_id = parts[2]
                    raw_model = body.get('model_id') if 'model_id' in body else None
                    if raw_model is not None:
                        raw_model = str(raw_model).strip()
                        if raw_model and not is_known_model(raw_model):
                            _json_response(self, 400,
                                           {'error': f'未知模型: {raw_model}'})
                            return
                    ok = set_member_model(chat_id, agent_id, raw_model or None)
                    if not ok:
                        _json_response(self, 404, {'error': 'chat 或 agent 找不到'})
                        return
                    _json_response(self, 200, {'ok': True})
                    return

                runner = get_or_create_session(chat_id, _bus)

                if action == 'messages':
                    text = body.get('text', '')
                    attachments = body.get('attachments', [])
                    runner.submit_user_message(text, attachments=attachments)
                    _json_response(self, 200, {'ok': True})
                    return
                if action == 'vote':
                    runner.request_vote()
                    _json_response(self, 200, {'ok': True})
                    return
                if action == 'force_close':
                    runner.request_force_close()
                    _json_response(self, 200, {'ok': True})
                    return
                if action == 'overturn':
                    runner.request_overturn()
                    _json_response(self, 200, {'ok': True})
                    return
                if action == 'invite':
                    aid = body.get('agent_id', '')
                    model_id = body.get('model_id')
                    if model_id:
                        model_id = str(model_id).strip()
                        if model_id and not is_known_model(model_id):
                            _json_response(self, 400,
                                           {'error': f'未知模型: {model_id}'})
                            return
                    ok = runner.invite_member(aid, model_override=(model_id or None))
                    _json_response(self, 200 if ok else 400, {'ok': ok})
                    return
                if action == 'kick':
                    aid = body.get('agent_id', '')
                    runner.kick_member(aid)
                    _json_response(self, 200, {'ok': True})
                    return
                if action == 'pause':
                    runner.pause()
                    _json_response(self, 200, {'ok': True})
                    return
                if action == 'resume':
                    runner.resume()
                    _json_response(self, 200, {'ok': True})
                    return
                if action == 'cancel_current':
                    runner.cancel_current()
                    _json_response(self, 200, {'ok': True})
                    return
                if action == 'archive':
                    path_str = runner.archive_summary()
                    _json_response(self, 200, {'ok': True, 'path': path_str})
                    return
                if action == 'disband':
                    chat = get_chat(chat_id)
                    if chat:
                        chat.status = 'disbanded'
                        update_chat(chat)
                    stop_session(chat_id)
                    _json_response(self, 200, {'ok': True})
                    return
                if action == 'delete':
                    stop_session(chat_id)
                    delete_chat(chat_id)
                    _json_response(self, 200, {'ok': True})
                    return

            _json_response(self, 404, {'error': 'not found'})
        except BrokenPipeError:
            return
        except Exception as e:
            try:
                _json_response(self, 500, {'error': str(e)})
            except Exception:
                pass

    # -------- helpers --------

    def _chat_to_dict(self, c: ChatMeta) -> dict:
        # 查 session runner 的运行状态（用于前端按钮状态初始化）
        is_running = False
        try:
            from .chat_session import _sessions, _sessions_lock
            with _sessions_lock:
                runner = _sessions.get(c.id)
            if runner:
                is_running = runner.is_running()
        except Exception:
            pass
        return {
            'id': c.id, 'name': c.name,
            'created_at': c.created_at, 'updated_at': c.updated_at,
            'status': c.status,
            'initial_topic': c.initial_topic,
            'vote_round': c.vote_round,
            'final_summary': c.final_summary,
            'paused': c.paused,
            'discussion_mode': c.discussion_mode,
            'is_running': is_running,
            'members': [self._member_to_dict(m) for m in c.members],
        }

    def _member_to_dict(self, m: ChatMember) -> dict:
        d = asdict(m)
        # 把当前生效的模型和家族标签也算出来给前端，前端不用再 join 一次
        info = get_model(m.model_override) if m.model_override else None
        d['model_info'] = {
            'id': info.id if info else None,
            'name': info.name if info else None,
            'family': info.family if info else None,
            'badge': info.badge if info else None,
        } if info else None
        # 对抗角色的 badge / 名称 / 描述也带上,前端 chip 上画小标
        d['role_info'] = role_to_public_dict(m.discussion_role)
        return d

    def _msg_to_dict(self, m: ChatMessage) -> dict:
        return asdict(m)

    def _serve_avatar(self, agent_id: str) -> None:
        # 首席秘书头像：用秘书自定义图（如果有）
        if agent_id == '__moderator__':
            ap = get_secretary_avatar_path()
            if ap and ap.exists():
                mime, _ = mimetypes.guess_type(ap.name)
                data = ap.read_bytes()
                self.send_response(200)
                self.send_header('Content-Type', mime or 'image/png')
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-cache')
                self.end_headers()
                self.wfile.write(data)
                return
            # 无自定义头像 → 404，前端走首字 fallback
            self.send_response(404)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        for a in list_agent_instances():
            if a.id == agent_id and a.avatar_path:
                p = Path(a.avatar_path)
                if p.exists():
                    mime, _ = mimetypes.guess_type(p.name)
                    data = p.read_bytes()
                    self.send_response(200)
                    self.send_header('Content-Type', mime or 'image/png')
                    self.send_header('Content-Length', str(len(data)))
                    self.send_header('Cache-Control', 'public, max-age=3600')
                    self.end_headers()
                    self.wfile.write(data)
                    return
        # 没头像 → 404，让前端走 onerror fallback（名字首字+渐变背景）
        self.send_response(404)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def _serve_sse(self) -> None:
        sid, q = _bus.subscribe()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('X-Accel-Buffering', 'no')
        self.end_headers()
        try:
            # 心跳协程：每 15s 发一个 ping
            stop_event = threading.Event()

            def ping():
                while not stop_event.is_set():
                    time.sleep(15)
                    try:
                        self.wfile.write(b': ping\n\n')
                        self.wfile.flush()
                    except Exception:
                        return

            t = threading.Thread(target=ping, daemon=True)
            t.start()

            while True:
                try:
                    event: ChatEvent = q.get(timeout=60)
                except Exception:
                    continue
                payload = {
                    'type': event.type,
                    'chat_id': event.chat_id,
                    'payload': event.payload,
                }
                line = 'data: ' + json.dumps(payload, ensure_ascii=False, default=_json_default) + '\n\n'
                try:
                    self.wfile.write(line.encode('utf-8'))
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    break
        finally:
            stop_event.set()
            _bus.unsubscribe(sid)


class _ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(port: int = 0, host: str = '127.0.0.1') -> tuple[_ThreadingServer, int]:
    """启动 HTTP server。

    port 入参:
      - 显式整数(>0):尝试绑那个端口,失败抛错
      - 0:走"固定端口策略" — 先试 MULTIAGENTCHAT_PORT 环境变量,
        否则试默认固定端口 50519;被占则 fallback 到 OS 随机分配
    """
    if port and port > 0:
        server = _ThreadingServer((host, port), Handler)
        return server, server.server_address[1]

    # port=0 → 固定端口策略
    import os
    candidates: list = []
    env_port = os.environ.get('MULTIAGENTCHAT_PORT', '').strip()
    if env_port.isdigit():
        candidates.append(int(env_port))
    candidates.append(50519)  # 默认固定开发端口,避免每次换 url
    candidates.append(0)      # 兜底:随机
    for p in candidates:
        try:
            server = _ThreadingServer((host, p), Handler)
            return server, server.server_address[1]
        except OSError:
            continue
    raise RuntimeError('无法绑定任何端口(包括随机)')


def get_event_bus() -> EventBus:
    return _bus

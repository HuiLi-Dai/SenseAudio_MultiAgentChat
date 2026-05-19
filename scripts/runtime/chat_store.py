"""持久化：群聊元数据 + 历史消息。

存储位置：~/.audioclaws/multiagentchat/
  chats.json                 - 所有群聊的索引（id, name, members, status, ts）
  chat-<id>/
    meta.json                - 群聊详情
    history.jsonl            - 消息历史（每行一条 JSON）
    overturned.json          - 已推翻方案历史
    archived.json            - 用户归档的最终结论
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import List, Optional


STORE_ROOT = Path.home() / '.audioclaws' / 'multiagentchat'

_lock = threading.RLock()  # 必须可重入：append_message 持锁时会调 update_chat


@dataclass
class ChatMember:
    agent_id: str
    name: str
    is_moderator: bool = False
    avatar_filename: Optional[str] = None
    # per-agent 模型路由：覆盖该成员在 chat 模式下使用的 model_id。
    # None = 用 audioclaw 当前全局模型（继承默认行为）。
    # 首席秘书这位成员的 model_override 由首席秘书设置驱动（secretary_store.model_id），
    # 不在创建群聊时单独存这里——避免两处状态不一致。
    model_override: Optional[str] = None
    # 讨论角色（'challenger' / 'data_skeptic' / 'pragmatist' / 'outlier' / None）。
    # 创建群聊时按 discussion_roles.assign_discussion_roles() 随机分配。
    # 首席秘书永远是 None（首席秘书不参与对抗角色）。
    discussion_role: Optional[str] = None
    # v2.1.0 R2: 加入时刻(unix 时间戳)。建群时初始成员 = 0(用 chat created_at 兜底);
    # 中途 invite 进来的 agent 用 time.time();首席秘书永远 = 0。
    # 作用:让 review/analysis/debate 阶段不只放行参与过 propose 的 agent,
    # 也放行"在当前轮 propose 之后"加入的 agent,并给他们专用 prompt(承认中途加入身份)。
    joined_at: float = 0.0


@dataclass
class ChatMeta:
    id: str
    name: str
    created_at: float
    updated_at: float
    members: List[ChatMember]
    status: str = 'active'  # active / disbanded / archived
    initial_topic: str = ''
    vote_round: int = 0     # 当前已经进行了多少轮投票
    final_summary: str = '' # 最终汇总（结束后填）
    paused: bool = False    # 用户暂停讨论；为 True 时不调度新轮次
    discussion_mode: str = 'quick'  # v1.6.1 讨论模式三选一:
                                     #   'quick'   — 快速:独立分析 + 独立投票
                                     #   'discuss' — 研讨:加一轮和谐讨论,允许合并方案优势
                                     #   'roast'   — 互怼:辩论赛,激烈挑刺,直到对方服输
                                     # 创建会话时选定,运行中不可改
    # v2.1.0: 顶层模式 — 协议讨论 vs 自由讨论(纯对话不走 5 阶段流水线)
    discussion_kind: str = 'protocol'  # 'protocol' / 'freestyle'
    freestyle_style: str = ''   # freestyle 模式下的群风格(严肃/轻松/诙谐/疗愈/头脑风暴/杠精/学术/自定义)
    freestyle_fallback_mode: str = 'quick'  # freestyle 模式遇到任务时降级走哪个协议风格


@dataclass
class ChatMessage:
    id: str
    chat_id: str
    role: str               # 'user' / 'agent' / 'moderator' / 'system'
    sender_id: str          # agent.id / 'user' / 'moderator'
    sender_name: str        # 显示名
    mentioned: List[str] = field(default_factory=list)  # @ 列表（agent_id 或 'user'）
    text: str = ''
    mode: str = 'chat'      # 'chat' / 'execute'
    attachments: List[dict] = field(default_factory=list)  # [{type, name, data_b64 / path}]
    timestamp: float = 0.0
    kind: str = 'message'   # 'message' / 'vote_request' / 'vote_ballot' / 'vote_result' / 'system_notice' / 'final_summary'
    extra: dict = field(default_factory=dict)


def _ensure_root() -> None:
    STORE_ROOT.mkdir(parents=True, exist_ok=True)


def _member_from_dict(d: dict) -> ChatMember:
    """容错构造 ChatMember：忽略未知字段。

    防御未来字段扩展（比如 voice 版 fork 加了 voice_id 字段，
    如果两个 skill 共用 STORE_ROOT 导致老 skill 读到带新字段的数据，
    用 ChatMember(**d) 会 unexpected keyword argument 直接 500）。
    """
    return ChatMember(
        agent_id=d.get('agent_id', ''),
        name=d.get('name', ''),
        is_moderator=bool(d.get('is_moderator', False)),
        avatar_filename=d.get('avatar_filename'),
        model_override=d.get('model_override') or None,
        discussion_role=d.get('discussion_role') or None,
        joined_at=float(d.get('joined_at') or 0.0),  # v2.1.0 R2: 老 chat 没此字段回退 0.0
    )


def _chat_dir(chat_id: str) -> Path:
    return STORE_ROOT / f'chat-{chat_id}'


def list_chats() -> List[ChatMeta]:
    _ensure_root()
    index = STORE_ROOT / 'chats.json'
    if not index.exists():
        return []
    try:
        data = json.loads(index.read_text(encoding='utf-8'))
    except Exception:
        return []
    out = []
    for d in data:
        members = [_member_from_dict(m) for m in d.get('members', [])]
        out.append(ChatMeta(
            id=d['id'],
            name=d['name'],
            created_at=d.get('created_at', 0),
            updated_at=d.get('updated_at', 0),
            members=members,
            status=d.get('status', 'active'),
            initial_topic=d.get('initial_topic', ''),
            vote_round=d.get('vote_round', 0),
            final_summary=d.get('final_summary', ''),
            paused=bool(d.get('paused', False)),
            discussion_mode=_normalize_discussion_mode(d),
            # v2.1.0 自由讨论
            discussion_kind=(d.get('discussion_kind') or 'protocol'),
            freestyle_style=(d.get('freestyle_style') or ''),
            freestyle_fallback_mode=(d.get('freestyle_fallback_mode') or 'quick'),
        ))
    return sorted(out, key=lambda c: -c.updated_at)


def _save_index(chats: List[ChatMeta]) -> None:
    _ensure_root()
    data = []
    for c in chats:
        cd = asdict(c)
        # members 已经是 dataclass，asdict 会递归
        data.append(cd)
    (STORE_ROOT / 'chats.json').write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )


_VALID_DISCUSSION_MODES = {'quick', 'discuss', 'roast'}


def _normalize_discussion_mode(d: dict) -> str:
    """从持久化 dict 里读 discussion_mode,兼容老字段 debate_enabled。"""
    mode = (d.get('discussion_mode') or '').strip()
    if mode in _VALID_DISCUSSION_MODES:
        return mode
    # 老数据:debate_enabled True → 'discuss',False/缺失 → 'quick'
    if d.get('debate_enabled'):
        return 'discuss'
    return 'quick'


def create_chat(name: str, members: List[ChatMember], initial_topic: str = '',
                 discussion_mode: str = 'quick',
                 discussion_kind: str = 'protocol',
                 freestyle_style: str = '',
                 freestyle_fallback_mode: str = 'quick') -> ChatMeta:
    with _lock:
        chat_id = uuid.uuid4().hex[:12]
        meta = ChatMeta(
            id=chat_id,
            name=name or f'群聊 {chat_id[:6]}',
            created_at=time.time(),
            updated_at=time.time(),
            members=members,
            status='active',
            initial_topic=initial_topic,
            discussion_mode=(discussion_mode if discussion_mode in _VALID_DISCUSSION_MODES else 'quick'),
            discussion_kind=('freestyle' if discussion_kind == 'freestyle' else 'protocol'),
            freestyle_style=freestyle_style or '',
            freestyle_fallback_mode=(freestyle_fallback_mode if freestyle_fallback_mode in _VALID_DISCUSSION_MODES else 'quick'),
        )
        _chat_dir(chat_id).mkdir(parents=True, exist_ok=True)
        (_chat_dir(chat_id) / 'meta.json').write_text(
            json.dumps(asdict(meta), ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        # 索引
        chats = list_chats()
        chats.insert(0, meta)
        _save_index(chats)
        return meta


def get_chat(chat_id: str) -> Optional[ChatMeta]:
    for c in list_chats():
        if c.id == chat_id:
            return c
    return None


def update_chat(meta: ChatMeta) -> None:
    with _lock:
        meta.updated_at = time.time()
        _chat_dir(meta.id).mkdir(parents=True, exist_ok=True)
        (_chat_dir(meta.id) / 'meta.json').write_text(
            json.dumps(asdict(meta), ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        chats = list_chats()
        replaced = False
        for i, c in enumerate(chats):
            if c.id == meta.id:
                chats[i] = meta
                replaced = True
                break
        if not replaced:
            chats.insert(0, meta)
        _save_index(chats)


def set_member_model(chat_id: str, agent_id: str, model_override: Optional[str]) -> bool:
    """更新某个 chat 里某个 member 的 model_override。

    返回 True 表示找到并更新；False 表示找不到。
    传 None / 空字符串 → 清空 override，回到 audioclaw 全局默认。
    """
    with _lock:
        meta = get_chat(chat_id)
        if meta is None:
            return False
        hit = False
        for m in meta.members:
            if m.agent_id == agent_id:
                m.model_override = model_override or None
                hit = True
                break
        if not hit:
            return False
    update_chat(meta)
    return True


def delete_chat(chat_id: str) -> None:
    with _lock:
        d = _chat_dir(chat_id)
        if d.exists():
            for p in sorted(d.rglob('*'), reverse=True):
                if p.is_file():
                    p.unlink()
                elif p.is_dir():
                    p.rmdir()
            d.rmdir()
        chats = [c for c in list_chats() if c.id != chat_id]
        _save_index(chats)


def append_message(chat_id: str, msg: ChatMessage) -> ChatMessage:
    with _lock:
        if not msg.id:
            msg.id = uuid.uuid4().hex[:16]
        if not msg.timestamp:
            msg.timestamp = time.time()
        d = _chat_dir(chat_id)
        d.mkdir(parents=True, exist_ok=True)
        with (d / 'history.jsonl').open('a', encoding='utf-8') as f:
            f.write(json.dumps(asdict(msg), ensure_ascii=False) + '\n')
        # 更新 chat updated_at
        meta = get_chat(chat_id)
        if meta:
            meta.updated_at = time.time()
            update_chat(meta)
    return msg


def list_messages(chat_id: str) -> List[ChatMessage]:
    d = _chat_dir(chat_id)
    f = d / 'history.jsonl'
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
            out.append(ChatMessage(**data))
        except Exception:
            continue
    return out


def add_overturned_proposal(chat_id: str, proposal: dict) -> None:
    """记录被用户推翻的方案，避免后续重复同一方向。"""
    with _lock:
        d = _chat_dir(chat_id)
        d.mkdir(parents=True, exist_ok=True)
        f = d / 'overturned.json'
        existing = []
        if f.exists():
            try:
                existing = json.loads(f.read_text(encoding='utf-8'))
            except Exception:
                pass
        existing.append({**proposal, 'overturned_at': time.time()})
        f.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding='utf-8')


def get_overturned_proposals(chat_id: str) -> list:
    f = _chat_dir(chat_id) / 'overturned.json'
    if not f.exists():
        return []
    try:
        return json.loads(f.read_text(encoding='utf-8'))
    except Exception:
        return []


def archive_to_file(chat_id: str, content: str, target_filename: str = 'archived.md') -> str:
    """把最终结论归档到群聊目录的 archived.md，返回路径。"""
    with _lock:
        d = _chat_dir(chat_id)
        d.mkdir(parents=True, exist_ok=True)
        f = d / target_filename
        f.write_text(content, encoding='utf-8')
        return str(f)

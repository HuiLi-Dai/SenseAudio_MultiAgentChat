"""自动响应 chat 的"继续 / 进入投票"提示,让 discuss/roast 卡住的 chat 自动收口。

监视最近的所有 A/B/C/D/E/F 测试 chat,如果最后一条消息是秘书的提示词
("回复继续 / 未收口 / 进入投票" 等),自动发"进入投票"让 chat 进入投票轮。

每 20s 轮询一次。
"""
from __future__ import annotations
import json
import time
import urllib.request
import urllib.error
from pathlib import Path

BASE = 'http://127.0.0.1:50519'
LOG = Path(__file__).resolve().parent / 'unblocker.log'

# 匹配秘书的"等用户回复"提示
PROMPT_KEYWORDS = [
    '回复"继续"', '回复继续', '未收口', '进入投票',
    '回复"投票"', '回复结束', '@用户',  # 终判 @用户 触发后用户可以选择再继续
]

# 自动响应文本(讨论轮 → 让进入投票)
UNBLOCK_REPLY = '进入投票'

# 测试会话前缀(只触发我们的测试 chat,不影响用户其它真实 chat)
TEST_PREFIXES = ('A1', 'A2', 'A3', 'A4', 'B', 'C', 'D-', 'E', 'F')

# 每个 chat 最多触发 2 次 unblock(避免无限循环)
UNBLOCK_LIMIT = 2


def log(msg: str) -> None:
    line = f'[{time.strftime("%H:%M:%S")}] {msg}'
    print(line, flush=True)
    with LOG.open('a', encoding='utf-8') as f:
        f.write(line + '\n')


def api_get(path: str):
    with urllib.request.urlopen(f'{BASE}{path}', timeout=15) as r:
        return json.loads(r.read())


def api_post(path: str, data=None):
    req = urllib.request.Request(
        f'{BASE}{path}',
        data=json.dumps(data or {}).encode(),
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def matches_test_chat(name: str) -> bool:
    return any(name.startswith(p) for p in TEST_PREFIXES)


def main():
    log('🔓 unblocker 启动')
    counts: dict[str, int] = {}  # chat_id -> 触发次数

    while True:
        try:
            chats = api_get('/api/chats').get('chats', [])
            for c in chats[:40]:
                cid = c.get('id', '')
                name = c.get('name', '')
                if not matches_test_chat(name):
                    continue
                if c.get('is_running'):
                    continue
                if counts.get(cid, 0) >= UNBLOCK_LIMIT:
                    continue

                msgs = api_get(f'/api/chats/{cid}/messages').get('messages', [])
                if not msgs:
                    continue
                last = msgs[-1]
                last_text = last.get('text', '') or ''
                last_role = last.get('role', '')

                # 只在秘书/moderator 提示后响应,不响应用户/agent 末尾
                if last_role not in ('moderator', 'system'):
                    continue
                if not any(k in last_text for k in PROMPT_KEYWORDS):
                    continue

                # 判断当前 chat 阶段:已有 final_summary 但提示用户继续? 也响应"满意"让真正收尾
                already_final = any(m.get('kind') == 'final_summary' for m in msgs)
                reply = '满意,采纳' if already_final else UNBLOCK_REPLY

                log(f'unblock {cid[:14]} [{name[:50]}]: 发"{reply}"')
                try:
                    api_post(f'/api/chats/{cid}/messages',
                             {'text': reply, 'attachments': []})
                    counts[cid] = counts.get(cid, 0) + 1
                except urllib.error.URLError as e:
                    log(f'  ✗ {e}')
                except Exception as e:
                    log(f'  ✗ {e}')
        except Exception as e:
            log(f'loop err: {e}')

        time.sleep(20)


if __name__ == '__main__':
    main()

"""D 组: 事件干预测试驱动 (推翻/收口/踢/邀/断网/继续)

每个 spec 含:
- 基本会话参数(mode/kind/agent/topic)
- 事件序列: 列表,每个 event 描述 "等待条件" + "动作"

事件序列举例:
[
  {'wait': 'final_summary', 'action': 'overturn', 'sleep': 5},
  {'wait': 'final_summary', 'action': None},
]
"""
from __future__ import annotations
import sys
import time
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_runner import (  # type: ignore
    api_get, api_post, log, pick_agents, analyze, write_report, REPORT_DIR
)


def has_kind(msgs, kinds):
    target = set(kinds) if isinstance(kinds, (list, set, tuple)) else {kinds}
    return any(m.get('kind') in target for m in msgs)


def count_kind(msgs, kind):
    return sum(1 for m in msgs if m.get('kind') == kind)


def wait_until(chat_id, predicate, max_wait=900, idle_kill=90, label=''):
    """轮询消息,直到 predicate(msgs) True 或 idle 超时"""
    last_count = -1
    last_change = time.time()
    start = time.time()
    msgs = []
    while time.time() - start < max_wait:
        try:
            r = api_get(f'/api/chats/{chat_id}/messages')
            msgs = r.get('messages', [])
            if predicate(msgs):
                log(f'  ✓ [{label}] 满足条件 ({len(msgs)} msgs, {int(time.time()-start)}s)')
                return msgs, True
            if len(msgs) != last_count:
                last_count = len(msgs)
                last_change = time.time()
                if len(msgs) % 5 == 0 or len(msgs) <= 10:
                    log(f'  ... [{label}] {len(msgs)} msgs ({int(time.time()-start)}s)')
            elif time.time() - last_change > idle_kill:
                log(f'  ⚠ [{label}] idle {idle_kill}s')
                return msgs, False
        except Exception as e:
            log(f'  ⚠ poll err: {e}')
        time.sleep(3)
    log(f'  ⚠ [{label}] timeout')
    return msgs, False


def wifi_off():
    log('  📡 关 wifi')
    subprocess.run(['networksetup', '-setairportpower', 'en0', 'off'], check=False)


def wifi_on():
    log('  📡 开 wifi')
    subprocess.run(['networksetup', '-setairportpower', 'en0', 'on'], check=False)


def build_body(spec, member_ids):
    return {
        'name': spec['name'],
        'member_ids': member_ids,
        'initial_topic': spec.get('topic', ''),
        'member_models': {aid: 'auto' for aid in member_ids},
        'auto_assign_models': True,
        'discussion_mode': spec.get('mode', 'quick'),
        'discussion_kind': spec.get('kind', 'protocol'),
        'freestyle_style': spec.get('freestyle_style', ''),
        'freestyle_fallback_mode': spec.get('freestyle_fallback', 'quick'),
    }


def run_event_spec(spec):
    """跑一个 D 组 spec"""
    name = spec['name']
    log('')
    log(f'{"=" * 70}')
    log(f'[{name}]  events={[e.get("action") for e in spec["events"]]}')
    log(f'{"=" * 70}')

    pool = api_get('/api/agents').get('agents', [])
    member_ids, warns = pick_agents(spec, pool)
    if len(member_ids) < 2:
        log(f'  ✗ agent 不够')
        return {'name': name, 'status': 'SKIPPED'}

    try:
        chat_id = api_post('/api/chats', build_body(spec, member_ids))['id']
    except Exception as e:
        log(f'  ✗ 建群失败: {e}')
        return {'name': name, 'status': 'FAILED', 'error': str(e)}
    log(f'  ✓ chat {chat_id}')

    event_logs = []
    for i, event in enumerate(spec['events']):
        wait_cond = event.get('wait')
        action = event.get('action')
        sleep_after = event.get('sleep', 5)
        label = f'event{i+1}'

        if wait_cond:
            # wait_cond 可以是 kind 字符串、kind 列表、或自定义 predicate 函数
            if callable(wait_cond):
                pred = wait_cond
            elif isinstance(wait_cond, str):
                pred = lambda msgs, k=wait_cond: has_kind(msgs, k)
            elif isinstance(wait_cond, dict):
                # 例 {'kind':'final_summary','count':2} 等到第 N 次出现
                kind = wait_cond['kind']
                cnt = wait_cond.get('count', 1)
                pred = lambda msgs, k=kind, n=cnt: count_kind(msgs, k) >= n
            else:
                pred = lambda msgs: True
            msgs, ok = wait_until(
                chat_id, pred,
                max_wait=event.get('max_wait', 900),
                idle_kill=event.get('idle_kill', 90),
                label=label,
            )
            event_logs.append(f'{label} wait={wait_cond}: {"OK" if ok else "TIMEOUT"} ({len(msgs)} msgs)')

        if action == 'overturn':
            log('  🔄 触发 overturn')
            api_post(f'/api/chats/{chat_id}/overturn')
        elif action == 'force_close':
            log('  🛑 触发 force_close')
            api_post(f'/api/chats/{chat_id}/force_close')
        elif action == 'vote':
            log('  🗳 触发主动 vote')
            api_post(f'/api/chats/{chat_id}/vote')
        elif action == 'kick':
            aid_to_kick = event.get('agent_id') or member_ids[-1]
            log(f'  👢 踢 {aid_to_kick}')
            api_post(f'/api/chats/{chat_id}/kick', {'agent_id': aid_to_kick})
        elif action == 'invite':
            # 找一个不在群里的 agent
            in_chat = set(member_ids)
            for a in pool:
                if a['id'] not in in_chat and a['name'] not in [
                    next((x['name'] for x in pool if x['id'] == mid), '')
                    for mid in in_chat
                ]:
                    log(f'  🤝 邀请 {a["name"]}')
                    api_post(f'/api/chats/{chat_id}/invite', {'agent_id': a['id']})
                    member_ids.append(a['id'])
                    break
        elif action == 'send_user_msg':
            text = event.get('text', '继续')
            log(f'  💬 用户消息: {text[:30]}')
            api_post(f'/api/chats/{chat_id}/messages', {'text': text, 'attachments': []})
        elif action == 'wifi_off':
            wifi_off()
        elif action == 'wifi_on':
            wifi_on()

        if sleep_after:
            time.sleep(sleep_after)

    # 最后再等一段时间收尾,看 chat 是否完成
    log('  ⏳ 终态等待 ...')
    msgs, _ = wait_until(chat_id, lambda m: False, max_wait=180, idle_kill=60, label='final')

    meta = api_get(f'/api/chats/{chat_id}')
    members = meta.get('members', [])
    stats = analyze(msgs, members)
    report = write_report(spec, chat_id, msgs, stats, warns + event_logs)
    log(f'  📝 {report}')
    return {
        'name': name, 'status': 'OK', 'chat_id': chat_id,
        'total_msgs': stats['total'], 'panels': stats['panel_count'],
        'warnings': warns + event_logs, 'report': str(report),
    }


# ============================ D 组 spec ============================

# D-Q1: quick 综合事件 — 推翻 + 强制收口
D_Q1 = {
    'name': 'D-Q1_quick综合事件-推翻收口-移动端搜索栏',
    'mode': 'quick', 'kind': 'protocol', 'agent_count': 5,
    'topic': '设计一个移动端搜索栏,要支持历史+热门+联想三种状态,给方案',
    'events': [
        {'wait': 'final_summary', 'action': 'overturn',
         'max_wait': 480, 'idle_kill': 70, 'sleep': 8},
        {'wait': {'kind': 'final_summary', 'count': 2}, 'action': None,
         'max_wait': 480, 'idle_kill': 70},
    ],
}

# D-Q2: quick + 踢 + 邀
D_Q2 = {
    'name': 'D-Q2_quick踢邀-表格分页设计',
    'mode': 'quick', 'kind': 'protocol', 'agent_count': 5,
    'topic': '设计一个 React 通用表格组件,要支持分页+排序+筛选,给方案',
    'events': [
        # 等到 propose_panel 出现(即抛方案完成),踢一个 agent
        {'wait': 'proposal_panel', 'action': 'kick',
         'max_wait': 240, 'idle_kill': 60, 'sleep': 8},
        # 邀请一个新 agent
        {'wait': None, 'action': 'invite', 'sleep': 5},
        # 等终判
        {'wait': 'final_summary', 'action': None,
         'max_wait': 400, 'idle_kill': 60},
    ],
}

# D-D1: discuss + 中途主动 vote 收口
D_D1 = {
    'name': 'D-D1_discuss中途主动投票-下班后第二事业选什么',
    'mode': 'discuss', 'kind': 'protocol', 'agent_count': 5,
    'topic': '上班族想搞副业,做内容/做小生意/卖技术服务三类怎么选,给完整建议',
    'events': [
        # 等到 proposal_panel 后主动 vote 强制进入投票
        {'wait': 'proposal_panel', 'action': 'vote',
         'max_wait': 240, 'idle_kill': 60, 'sleep': 8},
        {'wait': 'final_summary', 'action': None,
         'max_wait': 400, 'idle_kill': 60},
    ],
}

# D-R1: roast + 推翻
D_R1 = {
    'name': 'D-R1_roast推翻-996是否必要',
    'mode': 'roast', 'kind': 'protocol', 'agent_count': 5,
    'topic': '互联网公司 996 工作制是否必要,正反对决',
    'events': [
        {'wait': 'final_summary', 'action': 'overturn',
         'max_wait': 600, 'idle_kill': 80, 'sleep': 8},
        {'wait': {'kind': 'final_summary', 'count': 2}, 'action': None,
         'max_wait': 600, 'idle_kill': 80},
    ],
}

# D-F1: freestyle + 任务切换
D_F1 = {
    'name': 'D-F1_freestyle任务切换-从聊天到方案',
    'mode': 'quick', 'kind': 'freestyle', 'agent_count': 5,
    'topic': '随便聊聊,谁有空研究下区块链最近的进展',
    'freestyle_style': '',
    'freestyle_fallback': 'discuss',
    'events': [
        # 给 chat 一点时间自由讨论
        {'wait': None, 'action': None, 'sleep': 30},
        # 然后用户抛任务,看 freestyle 是否触发任务降级
        {'wait': None, 'action': 'send_user_msg',
         'text': '帮我做一个完整的区块链科普文档,要面向小白,有结构有案例,2000 字以上',
         'sleep': 5},
        # 等任务降级产生 final_summary
        {'wait': 'final_summary', 'action': None,
         'max_wait': 600, 'idle_kill': 80},
    ],
}

# D-N1: 断网重续 — quick mode,短任务
D_N1 = {
    'name': 'D-N1_断网重续-tip弹窗设计',
    'mode': 'quick', 'kind': 'protocol', 'agent_count': 4,
    'topic': '设计一个轻量级 toast 弹窗组件,显示成功/警告/错误三种,给方案',
    'events': [
        # 等 propose 进行 30s 后断网 30s
        {'wait': None, 'action': None, 'sleep': 30},
        {'wait': None, 'action': 'wifi_off', 'sleep': 30},
        {'wait': None, 'action': 'wifi_on', 'sleep': 10},
        # 等终判出现
        {'wait': 'final_summary', 'action': None,
         'max_wait': 600, 'idle_kill': 90},
    ],
}

D_SPECS = {
    'D-Q1': D_Q1, 'D-Q2': D_Q2, 'D-D1': D_D1, 'D-R1': D_R1,
    'D-F1': D_F1, 'D-N1': D_N1,
}


def main():
    target = sys.argv[1] if len(sys.argv) > 1 else 'ALL'
    if target == 'ALL':
        keys = list(D_SPECS.keys())
    elif target in D_SPECS:
        keys = [target]
    else:
        log(f'未知 target: {target}, 可用: {list(D_SPECS)}')
        return
    log(f'\n🚀 D 组开跑 {len(keys)}: {keys}')
    for k in keys:
        try:
            run_event_spec(D_SPECS[k])
        except Exception as e:
            log(f'✗ {k} EXCEPTION: {e}')
        time.sleep(5)


if __name__ == '__main__':
    main()

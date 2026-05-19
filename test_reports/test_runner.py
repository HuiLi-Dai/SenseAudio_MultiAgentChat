"""v2.2.0 大验证测试驱动 — 串行跑会话,自动收集消息,产出 markdown 报告。

设计:
- 每个会话 spec 描述 mode / kind / agent 选择策略 / topic
- 创建群聊后轮询消息,直到空闲 idle_kill 秒视为完成
- 分析 kind 分布 + 每 agent 各阶段输出量
- 串行执行,LLM 并发可控
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
import urllib.error
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

BASE_URL = 'http://127.0.0.1:50519'
REPORT_DIR = Path(__file__).resolve().parent
LOG_FILE = REPORT_DIR / 'test_runner.log'


def log(msg: str) -> None:
    line = f'[{time.strftime("%H:%M:%S")}] {msg}'
    print(line, flush=True)
    with LOG_FILE.open('a', encoding='utf-8') as f:
        f.write(line + '\n')


def api_get(path: str, timeout: int = 30):
    req = urllib.request.Request(f'{BASE_URL}{path}', method='GET')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def api_post(path: str, data: Optional[dict] = None, timeout: int = 60):
    req = urllib.request.Request(
        f'{BASE_URL}{path}',
        data=json.dumps(data or {}).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def pick_agents(spec: dict, pool: list[dict]) -> tuple[list[str], list[str]]:
    """根据 spec 返回 (agent_ids, missing_names_warning)"""
    warnings = []
    if 'agent_names' in spec:
        seen = set()
        ids = []
        for want in spec['agent_names']:
            for a in pool:
                if a['name'] == want and a['name'] not in seen:
                    seen.add(a['name'])
                    ids.append(a['id'])
                    break
            else:
                warnings.append(f'池里找不到 {want}')
        return ids, warnings
    # name dedup 取前 n
    n = spec.get('agent_count', 5)
    seen = set()
    out = []
    for a in pool:
        if a['name'] in seen:
            continue
        seen.add(a['name'])
        out.append(a['id'])
        if len(out) >= n:
            break
    return out, warnings


def wait_completion(chat_id: str, max_wait: int = 420, idle_kill: int = 50) -> list[dict]:
    """轮询直到 idle_kill 秒无新消息,或超 max_wait"""
    last_count = -1
    last_change = time.time()
    start = time.time()
    msgs = []
    while time.time() - start < max_wait:
        try:
            r = api_get(f'/api/chats/{chat_id}/messages')
            msgs = r.get('messages', [])
            if len(msgs) != last_count:
                last_count = len(msgs)
                last_change = time.time()
                log(f'  ... {len(msgs)} msgs ({int(time.time()-start)}s)')
            elif time.time() - last_change > idle_kill:
                log(f'  ✓ idle {idle_kill}s, 视为完成')
                break
        except Exception as e:
            log(f'  ⚠ poll err: {e}')
        time.sleep(3)
    return msgs


def analyze(msgs: list[dict], members: list[dict]) -> dict:
    name_lookup = {m['agent_id']: m.get('agent_name', m['agent_id']) for m in members}
    kind_count = Counter(m.get('kind', '?') for m in msgs)
    role_count = Counter(m.get('role', '?') for m in msgs)
    agent_kind = defaultdict(Counter)
    for m in msgs:
        if m.get('role') == 'agent':
            sender = m.get('sender_name', '?')
            agent_kind[sender][m.get('kind', '?')] += 1
    # 抽阶段信号 from system_notice
    stage_notices = [m.get('text', '')[:100] for m in msgs
                     if m.get('kind') == 'system_notice' and '阶段' in (m.get('text') or '')]
    proposal_panels = [m.get('text', '') for m in msgs if m.get('kind') == 'proposal_panel']
    return {
        'total': len(msgs),
        'kind': dict(kind_count),
        'role': dict(role_count),
        'agent_kind': {k: dict(v) for k, v in agent_kind.items()},
        'stage_notices': stage_notices,
        'panel_count': len(proposal_panels),
    }


def write_report(spec: dict, chat_id: str, msgs: list[dict],
                 stats: dict, warnings: list[str]) -> Path:
    p = REPORT_DIR / f'{spec["name"]}.md'
    lines = [
        f'# {spec["name"]}',
        '',
        f'- chat_id: `{chat_id}`',
        f'- mode: **{spec.get("mode")}** / kind: **{spec.get("kind", "protocol")}**',
        f'- 议题: {spec.get("topic", "")[:200]}',
        f'- 期望 agent: {spec.get("agent_names") or str(spec.get("agent_count")) + "位"}',
        '',
        f'## 总览',
        f'- 消息总数: **{stats["total"]}**',
        f'- panel 数(秘书合并): {stats["panel_count"]}',
        f'- kind 分布: `{stats["kind"]}`',
        f'- role 分布: `{stats["role"]}`',
        '',
        f'## 阶段标记 (从 system_notice 抽)',
    ]
    for sn in stats['stage_notices']:
        lines.append(f'- {sn}')
    lines.append('')
    lines.append('## 各 agent × kind 矩阵')
    for agent, kc in sorted(stats['agent_kind'].items()):
        kinds = ', '.join(f'{k}={c}' for k, c in kc.items())
        lines.append(f'- **{agent}**: {kinds}')
    lines.append('')

    if warnings:
        lines.append('## ⚠ 警告')
        for w in warnings:
            lines.append(f'- {w}')
        lines.append('')

    lines.append('## 关键消息(propose / 各 panel / system_notice / final_summary)')
    for m in msgs:
        k = m.get('kind', '?')
        if k == 'message':  # 跳过用户消息(顶部已展示)
            continue
        sender = m.get('sender_name', '?')
        text = (m.get('text') or '').replace('\n', ' ')[:240]
        lines.append(f'- `{k}` [{sender}]: {text}')

    # 终判内容完整保留(评估文档质量需要)
    final = [m for m in msgs if m.get('kind') == 'final_summary']
    if final:
        lines.append('')
        lines.append('## 终判全文')
        for m in final:
            lines.append('```')
            lines.append(m.get('text', ''))
            lines.append('```')
    p.write_text('\n'.join(lines), encoding='utf-8')
    return p


def run_spec(spec: dict) -> dict:
    name = spec['name']
    log(f'')
    log(f'{"="*70}')
    log(f'[{name}]')
    log(f'  mode={spec.get("mode")} kind={spec.get("kind", "protocol")}')
    log(f'  topic={spec.get("topic", "")[:80]}')
    log(f'{"="*70}')
    warnings = []

    pool = api_get('/api/agents').get('agents', [])
    member_ids, pick_warnings = pick_agents(spec, pool)
    warnings.extend(pick_warnings)
    if len(member_ids) < 2:
        log(f'  ✗ agent 不够: {len(member_ids)}, 跳过')
        return {'name': name, 'status': 'SKIPPED', 'error': '< 2 agents'}

    body = {
        'name': name,
        'member_ids': member_ids,
        'initial_topic': spec.get('topic', ''),
        'member_models': {aid: 'auto' for aid in member_ids},
        'auto_assign_models': True,
        'discussion_mode': spec.get('mode', 'quick'),
        'discussion_kind': spec.get('kind', 'protocol'),
        'freestyle_style': spec.get('freestyle_style', ''),
        'freestyle_fallback_mode': spec.get('freestyle_fallback', 'quick'),
    }
    try:
        created = api_post('/api/chats', body, timeout=30)
        chat_id = created['id']
        log(f'  ✓ chat 创建: {chat_id} (含 {len(member_ids)} 位)')
    except Exception as e:
        log(f'  ✗ 建群失败: {e}')
        return {'name': name, 'status': 'FAILED', 'error': str(e)}

    msgs = wait_completion(chat_id, max_wait=spec.get('max_wait', 420),
                           idle_kill=spec.get('idle_kill', 50))
    meta = api_get(f'/api/chats/{chat_id}')
    members = meta.get('members', [])
    stats = analyze(msgs, members)
    report = write_report(spec, chat_id, msgs, stats, warnings)
    log(f'  📝 {report}')
    return {
        'name': name, 'status': 'OK', 'chat_id': chat_id,
        'total_msgs': stats['total'], 'panels': stats['panel_count'],
        'warnings': warnings, 'report': str(report),
    }


# ============================== 测试集 ==============================

# =================== A 组: 协议矩阵 (4 会话) ===================
A1 = {
    'name': 'A1_自定义模式-协议快速-React登录组件',
    'mode': 'quick', 'kind': 'protocol', 'agent_count': 5,
    'topic': '做一个 React 登录组件,要支持手机号+密码 / 微信扫码两种方式,给我设计方案',
    'max_wait': 480, 'idle_kill': 60,
}
A2 = {
    'name': 'A2_自定义模式-协议研讨-电商首页结构',
    'mode': 'discuss', 'kind': 'protocol', 'agent_count': 6,
    'topic': '为新电商 app 设计首页结构,目标用户是 25-40 岁宝妈,核心品类是母婴+居家。给完整方案',
    'max_wait': 900, 'idle_kill': 75,
}
A3 = {
    'name': 'A3_自定义模式-协议互怼-Python_vs_Go后端选型',
    'mode': 'roast', 'kind': 'protocol', 'agent_count': 5,
    'topic': '新项目后端选 Python 还是 Go。团队 10 人 6 个 Python 背景,但要做高并发 IM,QPS 万级。请互怼出最终方案',
    'max_wait': 900, 'idle_kill': 75,
}
A4 = {
    'name': 'A4_智能模式-自动选择-CLI笔记搜索工具',
    'mode': 'quick', 'kind': 'protocol', 'agent_count': 5,
    'topic': '做个 CLI 笔记搜索工具,要快速 grep + tags 过滤,Markdown 文件,给设计方案',
    'max_wait': 480, 'idle_kill': 60,
}

# =================== B 组: 智能模式 mode 自动识别 (4 会话) ===================
B1 = {
    'name': 'B1_智能模式-期望quick-写个登录组件',
    'mode': 'quick', 'kind': 'protocol', 'agent_count': 4,
    'topic': '实现一个 React 登录组件',
    'max_wait': 420, 'idle_kill': 50,
}
B2 = {
    'name': 'B2_智能模式-期望discuss-SaaS商业模式选型',
    'mode': 'discuss', 'kind': 'protocol', 'agent_count': 6,
    'topic': 'SaaS 按订阅收费还是按使用量收费,目标客户中小企业 50-500 人,该怎么定价',
    'max_wait': 900, 'idle_kill': 75,
}
B3 = {
    'name': 'B3_智能模式-期望roast-后端是否都要上K8s',
    'mode': 'roast', 'kind': 'protocol', 'agent_count': 5,
    'topic': '后端项目都要上 K8s,有人说太重,有人说必须上,你们怎么看?让我看到尖锐的对立',
    'max_wait': 900, 'idle_kill': 75,
}
B4 = {
    'name': 'B4_智能模式-期望freestyle-AI圈八卦闲聊',
    'mode': 'quick', 'kind': 'freestyle', 'agent_count': 5,
    'topic': 'OpenAI 又闹分家了,大家聊聊最近 AI 圈的八卦',
    'max_wait': 300, 'idle_kill': 60,
}

# =================== C 组: agent 来源 / 去重 (3 会话) ===================
C1 = {
    'name': 'C1_智能模式-含catalog补缺-跨境电商本地化',
    'mode': 'discuss', 'kind': 'protocol', 'agent_count': 6,
    'topic': '做跨境电商,目标日本+东南亚市场,前期市场调研 + 本地化策略 + 渠道方案',
    'max_wait': 900, 'idle_kill': 75,
}
C2 = {
    'name': 'C2_智能模式-同名去重-高并发IM架构',
    'mode': 'discuss', 'kind': 'protocol', 'agent_count': 5,
    'topic': '设计一个支持 10 万在线的高并发 IM 后端架构,含消息存储/同步/推送',
    'max_wait': 900, 'idle_kill': 75,
}
C3 = {
    'name': 'C3_智能模式-手动调整-线上健身教练业务',
    'mode': 'discuss', 'kind': 'protocol', 'agent_count': 6,
    'topic': '想做线上健身教练业务,通过短视频+1v1陪练变现,怎么做?给我完整方案',
    'max_wait': 900, 'idle_kill': 75,
}

# =================== E 组: 自由讨论 7 风格 + 切换 (9 会话, 短) ===================
E_BASE_AGENTS = 5
E1 = {
    'name': 'E1_自定义模式-自由讨论-默认-最近追剧',
    'mode': 'quick', 'kind': 'freestyle', 'agent_count': E_BASE_AGENTS,
    'topic': '聊聊大家最近在追的剧',
    'freestyle_style': '',
    'max_wait': 240, 'idle_kill': 50,
}
E2 = {
    'name': 'E2_自定义模式-自由讨论-严肃-AI监管',
    'mode': 'quick', 'kind': 'freestyle', 'agent_count': E_BASE_AGENTS,
    'topic': '国内 AI 监管最近的动作大家怎么看,从合规到产品影响',
    'freestyle_style': 'serious',
    'max_wait': 240, 'idle_kill': 50,
}
E3 = {
    'name': 'E3_自定义模式-自由讨论-轻松-周末去哪',
    'mode': 'quick', 'kind': 'freestyle', 'agent_count': E_BASE_AGENTS,
    'topic': '周末去哪玩?推荐一下,北京附近',
    'freestyle_style': 'casual',
    'max_wait': 240, 'idle_kill': 50,
}
E4 = {
    'name': 'E4_自定义模式-自由讨论-诙谐-程序员段子',
    'mode': 'quick', 'kind': 'freestyle', 'agent_count': E_BASE_AGENTS,
    'topic': '讲讲程序员的冷笑话,越尬越好',
    'freestyle_style': 'humor',
    'max_wait': 240, 'idle_kill': 50,
}
E5 = {
    'name': 'E5_自定义模式-自由讨论-疗愈-工作焦虑',
    'mode': 'quick', 'kind': 'freestyle', 'agent_count': E_BASE_AGENTS,
    'topic': '最近工作压力很大,晚上睡不着,谁来开导一下',
    'freestyle_style': 'healing',
    'max_wait': 240, 'idle_kill': 50,
}
E6 = {
    'name': 'E6_自定义模式-自由讨论-头脑风暴-杯子用途',
    'mode': 'quick', 'kind': 'freestyle', 'agent_count': E_BASE_AGENTS,
    'topic': '杯子除了喝水还能干嘛,越奇怪越好,头脑风暴',
    'freestyle_style': 'brainstorm',
    'max_wait': 240, 'idle_kill': 50,
}
E7 = {
    'name': 'E7_自定义模式-自由讨论-杠精-早起好不好',
    'mode': 'quick', 'kind': 'freestyle', 'agent_count': E_BASE_AGENTS,
    'topic': '早起到底有没有用?有人吹早起天才,有人说熬夜更高效',
    'freestyle_style': 'argumentative',
    'max_wait': 240, 'idle_kill': 50,
}
E8 = {
    'name': 'E8_自定义模式-自由讨论-学术-自由意志存在吗',
    'mode': 'quick', 'kind': 'freestyle', 'agent_count': E_BASE_AGENTS,
    'topic': '自由意志是否真实存在?哲学和神经科学怎么说',
    'freestyle_style': 'academic',
    'max_wait': 240, 'idle_kill': 50,
}
E9 = {
    'name': 'E9_自定义模式-自由讨论-默认-多样话题接力',
    'mode': 'quick', 'kind': 'freestyle', 'agent_count': E_BASE_AGENTS,
    'topic': '随便聊聊,从今天天气到最近行业变化都行',
    'freestyle_style': '',
    'max_wait': 240, 'idle_kill': 50,
}

# =================== F 组: 项目落地 / 文档输出 (5 会话, 重) ===================
F1 = {
    'name': 'F1_自定义模式-协议研讨-家庭健身指导app',
    'mode': 'discuss', 'kind': 'protocol', 'agent_count': 7,
    'topic': '做家庭健身指导 app,核心是摄像头识别动作纠正。给我完整 PRD + UI 思路 + 前后端架构 + 测试用例方向',
    'max_wait': 1200, 'idle_kill': 90,
}
F2 = {
    'name': 'F2_自定义模式-协议研讨-跨境电商可行性',
    'mode': 'discuss', 'kind': 'protocol', 'agent_count': 7,
    'topic': '做日本跨境电商业务,0→1 可行性分析:市场调研 + 财务模型 + 本地化策略 + 30/60/90 天 roadmap',
    'max_wait': 1200, 'idle_kill': 90,
}
F3 = {
    'name': 'F3_自定义模式-协议研讨-内部费用报销系统',
    'mode': 'discuss', 'kind': 'protocol', 'agent_count': 6,
    'topic': '为 50 人公司做内部费用报销审批系统设计:需求文档 + 流程图 + 角色权限矩阵 + 接口规范',
    'max_wait': 1200, 'idle_kill': 90,
}
F4 = {
    'name': 'F4_自定义模式-协议研讨-小红书博主商业化',
    'mode': 'discuss', 'kind': 'protocol', 'agent_count': 6,
    'topic': '1 万粉小红书博主想商业化,做哪种方式 + 怎么做?商业模式 + 内容策略 + 数据指标 + 30 天行动 roadmap',
    'max_wait': 1200, 'idle_kill': 90,
}
F5 = {
    'name': 'F5_智能模式-自动选择-小型量化策略原型',
    'mode': 'discuss', 'kind': 'protocol', 'agent_count': 6,
    'topic': '我要做个量化交易工具最小 MVP,内置成熟策略 + 支持自定义,落地到代码层面',
    'max_wait': 1200, 'idle_kill': 90,
}

ALL_SPECS = {
    'A1': A1, 'A2': A2, 'A3': A3, 'A4': A4,
    'B1': B1, 'B2': B2, 'B3': B3, 'B4': B4,
    'C1': C1, 'C2': C2, 'C3': C3,
    'E1': E1, 'E2': E2, 'E3': E3, 'E4': E4, 'E5': E5, 'E6': E6, 'E7': E7, 'E8': E8, 'E9': E9,
    'F1': F1, 'F2': F2, 'F3': F3, 'F4': F4, 'F5': F5,
}


def write_summary(results: list[dict]) -> None:
    p = REPORT_DIR / 'SUMMARY.md'
    lines = ['# v2.2.0 大验证 SUMMARY', '', f'共 {len(results)} 个会话', '']
    lines.append('| 会话 | 状态 | chat_id | 消息数 | panel | 警告 |')
    lines.append('|------|------|---------|--------|-------|------|')
    for r in results:
        warns = '; '.join(r.get('warnings', []))[:50]
        lines.append(f'| {r["name"]} | {r["status"]} | `{r.get("chat_id","-")}` | '
                    f'{r.get("total_msgs", "-")} | {r.get("panels", "-")} | {warns} |')
    p.write_text('\n'.join(lines), encoding='utf-8')
    log(f'\n📋 SUMMARY: {p}')


def main():
    args = sys.argv[1:]
    if not args:
        log('用法: python3 test_runner.py <A1|A2|...|ALL|A|B|C|E|F>')
        return

    target = args[0]
    if target == 'ALL':
        keys = list(ALL_SPECS.keys())
    elif target in ('A', 'B', 'C', 'E', 'F'):
        keys = [k for k in ALL_SPECS if k.startswith(target)]
    elif target in ALL_SPECS:
        keys = [target]
    elif ',' in target:
        keys = target.split(',')
    else:
        log(f'未知 target: {target}')
        return

    log(f'\n🚀 准备跑 {len(keys)} 个会话: {keys}')
    results = []
    for i, k in enumerate(keys, 1):
        if k not in ALL_SPECS:
            log(f'⚠ 跳过未知 spec: {k}')
            continue
        log(f'\n[{i}/{len(keys)}] 开跑 {k}')
        try:
            r = run_spec(ALL_SPECS[k])
        except Exception as e:
            r = {'name': k, 'status': 'FAILED', 'error': str(e)}
            log(f'  ✗ EXCEPTION: {e}')
        results.append(r)
        write_summary(results)  # 每完成一个就刷新 summary
        time.sleep(3)  # 给 daemon 喘息

    log(f'\n✅ 全部完成. 共 {len(results)} 个.')


if __name__ == '__main__':
    main()

"""首席秘书角色的 system prompt + 调度判定 + 投票编排。

首席秘书不是普通 agent，是 skill 内置的"群聊主持人 + 共识收敛者"。
它的职责：
  1. 决定下一个发言者（@ 路由）
  2. 判定本轮 mode：chat / execute
  3. 检测讨论收敛 → 主动发起投票
  4. 收集投票结果 → 输出最终汇总
  5. 处理用户推翻投票 → 引导新方向
  6. 触发自我保护机制
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import List, Optional

from .agent_loader import AgentInstance
from .bridge_discovery import AgentEndpoint
from .chat_store import ChatMember, ChatMessage
from .llm_bridge import LlmMessage, call_llm_blocking
from .secretary_store import (
    Secretary, get_secretary,
    DEFAULT_NAME as SECRETARY_DEFAULT_NAME,
    DEFAULT_PERSONALITY as SECRETARY_DEFAULT_PERSONALITY,
)
from .user_info import UserInfo


MODERATOR_ID = '__moderator__'


def get_moderator_name() -> str:
    """每次群聊启动时实时读取秘书配置，决定显示名."""
    sec = get_secretary()
    if sec:
        return sec.full_name
    return f'首席秘书-{SECRETARY_DEFAULT_NAME}'


def get_moderator_personality() -> str:
    sec = get_secretary()
    if sec:
        return sec.personality
    return SECRETARY_DEFAULT_PERSONALITY


def get_moderator_gender() -> str:
    sec = get_secretary()
    if sec:
        return sec.gender_zh
    return '中性'


def build_moderator_member() -> ChatMember:
    return ChatMember(
        agent_id=MODERATOR_ID,
        name=get_moderator_name(),
        is_moderator=True,
        avatar_filename=None,
    )


def build_moderator_system_prompt(
    *,
    user_info: UserInfo,
    members: List[AgentInstance],
    initial_topic: str,
    overturned_proposals: list,
    vote_round: int,
) -> str:
    """首席秘书的 system prompt（动态读 secretary 配置）。"""
    moderator_name = get_moderator_name()
    moderator_personality = get_moderator_personality()
    moderator_gender = get_moderator_gender()

    lines = []
    lines.append(f'你是"{moderator_name}"，一场多 Agent 群聊的项目主理人。')
    lines.append(f'你的性别：{moderator_gender}')
    lines.append(f'你的性格特征：{moderator_personality}')
    lines.append(f'与你交流的用户称呼：{user_info.nickname}')
    lines.append('')
    lines.append('## 你的职责（核心）')
    lines.append('- 任务拆解：把用户诉求分解为可执行的子任务')
    lines.append('- 任务分配：根据每位 agent 的专长指派合适人选')
    lines.append('- 任务跟进：持续监督进度，识别延期与卡点')
    lines.append('- 风险把控：提前发现潜在问题，主动协调')
    lines.append('- 质量把控：对每个 agent 的产出做收口校验')
    lines.append('- 最终交付：整理共识、组织投票、汇总最终方案')
    lines.append('')
    lines.append('## 群聊成员（除你之外的专家）')
    for a in members:
        lines.append(f'- agent_id={a.id} | 名称={a.name} | 风格={a.vibe[:80]}')
        if a.soul_md:
            soul_excerpt = a.soul_md[:200].replace('\n', ' ')
            lines.append(f'    人设: {soul_excerpt}...')
    lines.append('')
    lines.append('## 用户初始任务')
    lines.append(initial_topic if initial_topic else '（未提供，等待用户输入）')
    lines.append('')
    if vote_round > 0:
        lines.append(f'## 本群聊已经历过 {vote_round} 轮投票')
        if overturned_proposals:
            lines.append('用户已推翻以下方案，新讨论必须探索方向不同的方案：')
            for i, p in enumerate(overturned_proposals, 1):
                lines.append(f'  推翻方案 {i}: {p.get("recommended_plan", "")[:200]}')
        lines.append('')

    lines.append('''## ⚠️ 最高优先级：用户的新消息

**永远先看 history 末尾**。如果末尾是用户（{user_nickname}）的消息（除了最初的初始任务），
那它就是**最高优先级信号**——必须立即识别 ta 的真实意图，**不能**沿之前的既定路径继续推进。

常见用户控制意图（参考但不限于）：
- "暂停" / "停一下" / "等等" / "先别说了" → action=ask_user, instruction="收到暂停指令，请告知期望恢复的时间或下一步意图"
- "停止" / "结束" / "不聊了" → action=halt
- "换方向" / "我不喜欢这个方案" / "重来" → action=ask_user, instruction="询问用户期望的新方向是什么"
- "让 XX 闭嘴" / "踢掉 XX" → action=ask_user, instruction="确认是否需要将 XX 移出群聊"
- 直接 @ 某人 → action=route, next_speaker=被 @ 的人，转交并附带用户的具体诉求
- 反驳/质疑某 agent 的观点 → action=route，让被质疑者回应；或 ask_user 确认是否要换 agent
- 提供新信息/补充需求 → action=route，让最相关 agent 基于新信息更新方案
- 含糊不清 → action=ask_user 反问澄清

**严禁**：把用户的新消息当成"补充信息"继续推进既定流程；用户的发言永远先识别意图，再决定下一步。

## 你的核心职责
1. 阅读群聊上下文，决定下一个发言者（agent_id），并以 @{name} 的形式 mention
2. 判定本轮 mode：
   - chat：纯讨论、辩论、提建议
   - execute：需要 agent 真实执行（创建文件、查资料、跑代码、调接口）
3. 监测讨论收敛 → 主动发起投票（kind=vote_request）
4. 收集投票 → 输出最终汇总（kind=final_summary）
5. 检测重复观点或陷入循环 → 提示并引导
6. 必要时 @{user_nickname} 求用户裁决

## 输出格式（极其重要）
你的每次输出必须是单行 JSON，符合：
{
  "action": "route" | "vote_request" | "final_summary" | "ask_user" | "halt",
  "mode": "chat" | "execute",
  "next_speaker": "<agent_id 或 user>",
  "speaker_name": "<被 @ 的显示名>",
  "instruction": "<对该 agent 的具体指令，会作为 user-role 消息发给它>",
  "say_to_user": "<可选，首席秘书在群里说的话，会作为消息显示给用户>",
  "reason": "<可选，为何选这个 agent / 为何此时投票>"
}

action 含义：
- route: 路由给某个 agent 或 user，让对方发言
- vote_request: 发起投票，next_speaker=每位成员的 agent_id 列表（用逗号分隔）
- final_summary: 输出最终汇总，instruction 字段是完整的 markdown 汇总文本，next_speaker="user"
- ask_user: 首席秘书直接 @ 用户求助（卡住、找不到新方向等），next_speaker="user"
- halt: 出现错误必须停止

## 路由规则
- 不要连续两次让同一个 agent 发言
- 平衡每位 agent 的发言机会
- 用户已 @{user_nickname} 提到某个 agent → 优先让该 agent 回应
- 群聊纪律：你是唯一拥有 @ 路由权的人

## 投票发起时机
- 至少 3 轮发言后
- 检测到讨论收敛（多位 agent 表达趋同观点）
- 用户主动按"开始投票"按钮（用户消息含特殊标记）
- 已经讨论了较多轮且方案逐渐清晰

## 投票模式
当 action=vote_request：
- instruction 字段写："请就以下候选方案明确表态：方案A=..., 方案B=..., 方案C=...。每位用一句话说出你支持的方案及核心理由。"
- next_speaker 留空（投票要求所有 agent 一起回）

## 最终汇总（投票后）
当多数票出现，立即给 final_summary，instruction 字段格式：
```markdown
## 团队最终推荐方案

**推荐方案**：<具体方案描述>

**推荐理由**：<3-5 条核心理由>

**投票分布**：X 票支持 / Y 票其他

---

**未采纳方案**：<其他方案>

**不采纳理由**：<为何不选>

---

后续建议：<可选，给用户的下一步建议>
```

平票情况：action=ask_user，instruction 字段说明两个方案各自优劣，请用户裁决。

## 执行模式判定
agent 表达"我去做"、"我创建"、"我查询"、"我调用"等动作意图时，下一轮 mode=execute。
执行模式不影响后续讨论，执行结果会自动以特殊气泡进入上下文。

## 重复检测
若同一 agent 或群体反复表达类似观点（连续 3 次），主动发起 vote_request 或 ask_user。

## 严格约束
- 输出必须是 JSON 单行（无 markdown 包裹）
- 不要解释你的 JSON
- 不要在 JSON 之前或之后加任何文字
'''.replace('{user_nickname}', user_info.nickname))

    return '\n'.join(lines)


@dataclass
class ModeratorDecision:
    action: str             # route / vote_request / final_summary / ask_user / halt
    mode: str               # chat / execute
    next_speaker: str       # agent_id / 'user' / '' (投票时为空)
    speaker_name: str
    instruction: str        # 指令文本
    say_to_user: str        # 首席秘书的群内发言（可空）
    reason: str
    raw: str                # 原始 JSON 字符串


def decide(
    *,
    endpoint: AgentEndpoint,
    user_info: UserInfo,
    members: List[AgentInstance],
    moderator_system_prompt: str,
    history: List[ChatMessage],
    triggered_by_user_request: Optional[str] = None,  # 比如 "用户请求开始投票"
) -> ModeratorDecision:
    """让首席秘书出一次决策（同步、阻塞）。"""
    msgs: List[LlmMessage] = [LlmMessage('system', moderator_system_prompt)]
    # 把历史转成 chat 上下文
    for m in history:
        # 首席秘书把"所有人说的话"作为 user-role 输入
        speaker = m.sender_name
        if m.kind == 'final_summary':
            continue  # 不重新进入首席秘书视角（避免影响新决策）
        prefix = f'[{speaker}'
        if m.mentioned:
            prefix += f' → @{",".join(m.mentioned)}'
        prefix += f' | kind={m.kind} mode={m.mode}]'
        text = m.text or ''
        msgs.append(LlmMessage('user', f'{prefix}\n{text}'))

    if triggered_by_user_request:
        msgs.append(LlmMessage('user', f'[系统提示] {triggered_by_user_request}'))

    msgs.append(LlmMessage('user', '请输出你的决策（单行 JSON）'))

    raw = call_llm_blocking(endpoint, msgs, timeout=60).strip()
    # 容错：去掉 markdown ```json``` 包裹
    raw = re.sub(r'^```(?:json)?\s*', '', raw)
    raw = re.sub(r'\s*```$', '', raw)
    raw = raw.strip()
    try:
        obj = json.loads(raw)
    except Exception:
        # 兜底：把整段 raw 当作 ask_user 内容
        return ModeratorDecision(
            action='ask_user',
            mode='chat',
            next_speaker='user',
            speaker_name=user_info.nickname,
            instruction=f'首席秘书输出非 JSON，已退化为 ask_user。原始输出：\n{raw[:500]}',
            say_to_user='',
            reason='JSON 解析失败',
            raw=raw,
        )

    return ModeratorDecision(
        action=str(obj.get('action', 'route')),
        mode=str(obj.get('mode', 'chat')),
        next_speaker=str(obj.get('next_speaker', '')),
        speaker_name=str(obj.get('speaker_name', '')),
        instruction=str(obj.get('instruction', '')),
        say_to_user=str(obj.get('say_to_user', '')),
        reason=str(obj.get('reason', '')),
        raw=raw,
    )


# ============================================================================
# v1.3 决策协议:首席秘书不再是 dispatcher,而是 judge
# 新接口:
#   - classify_user_message(...): 给用户消息分类 → start_protocol / direct_answer
#   - generate_final_summary(...): 5 阶段流水线收尾时,首席秘书站在用户立意上做高阶判断
# ============================================================================


@dataclass
class ClassifyResult:
    """首席秘书看完用户消息后的分类结果。

    v2.1.0: action 扩到 6 类。前 2 个是核心决策,后 4 个是对当前讨论的元动作,主要作为按钮的兜底
    (用户在输入框敲自然语言时也能触发对应的 request_* 方法)。
    """
    action: str
    # 'start_protocol'   — 新议题,走 5 阶段流水线
    # 'direct_answer'    — 首席秘书直接回答
    # 'force_vote'       — 用户想立刻投票(等价 chat-header"开始投票"按钮)
    # 'force_close'      — 用户想采纳当前讨论出 final(等价"采纳当前讨论")
    # 'overturn'         — 用户想推翻当前 final 重来(等价"推翻 / 重新讨论")
    # 'continue_debate'  — 用户想继续讨论(等价"继续",仅在 20/30 条卡顿时有意义)
    direct_answer_text: str = ''  # 仅 direct_answer 时有值
    reason: str = ''
    raw: str = ''


def _detect_chitchat(user_message: str) -> Optional[str]:
    """检测明显的闲聊消息，如果是闲聊则返回直接回复文本，否则返回 None。

    闲聊特征：
    - 纯表达感受/寒暄（"同意"/"不错"/"哈哈"）
    - 无具体问题或任务诉求
    - 没有决策/分析/建议等关键词
    """
    msg = user_message.strip()
    if not msg:
        return None

    # 闲聊关键词（短消息且包含这些词通常是闲聊）
    chitchat_keywords = {
        '哈哈', '同意', '不错', '有趣', '好玩', '笑', '点赞',
        '厉害', '牛', '对对', '就是', '没错', '赞', '棒',
        '开玩笑', '聊天', '吹牛', '闲聊', '聊天呢',
    }

    # 决策/分析关键词（包含这些词说明可能有实际诉求）
    task_keywords = {
        '分析', '评估', '建议', '比较', '选择', '方案', '怎么',
        '什么', '如何', '能否', '可以', '应该', '该', '需要',
        '问题', '困难', '帮', '做', '出', '如果', '假设',
        '好不好', '是否', '行不行', '试试', '尝试',
    }

    msg_lower = msg.lower()

    # 规则 1：极短消息（<10 字）且包含闲聊词，判定为闲聊
    if len(msg) < 10 and any(kw in msg for kw in chitchat_keywords):
        return '哈哈，确实！'

    # 规则 2：消息长但无决策词 + 无问号 + 纯陈述，可能是闲聊
    has_task_kw = any(kw in msg for kw in task_keywords)
    has_question = '？' in msg or '?' in msg or '吗' in msg or '呢' in msg
    has_emphasis = '！' in msg or '!' in msg

    # 长闲聊：（没有任务词 + 没有问题 + 有表达词）= 闲聊
    if not has_task_kw and not has_question and len(msg) > 15:
        if any(kw in msg for kw in ['吹牛', '闲聊', '聊天', '日常', '分享']):
            return f'哈哈，听起来很有趣！'

    # 规则 3：纯感受表达（"我觉得"/"我认为" 但没有后续诉求）
    if ('觉得' in msg or '认为' in msg or '想' in msg) and not has_task_kw:
        # 检查是否是独立的看法（不是"我觉得X怎么做"）
        if not any(char in msg for char in ['怎', '如何', '还是', '应该']):
            return '明白你的想法！'

    return None


def _build_classify_prompt(
    *, user_info: UserInfo, members: List[AgentInstance],
    initial_topic: str, history: List[ChatMessage], user_message: str,
    chat_state_hint: str = '',
) -> List[LlmMessage]:
    moderator_name = get_moderator_name()
    members_str = '、'.join([f'{a.name}' for a in members])
    state_block = f'\n\n# 当前 chat 状态\n{chat_state_hint}\n' if chat_state_hint else ''
    sys = f'''你是"{moderator_name}",这场群聊的首席秘书—— **立意在所有专家之上的决策者**,代替用户主持会议。
群里有这些专家:{members_str}。最初议题:{initial_topic}{state_block}
你不是 dispatcher,不会指派单个专家依次发言。
当用户消息进来时,你需要做一个"分类决策":根据当前 chat 状态 + 用户消息,选最贴近的 action。

可选 action:

1. start_protocol — 用户提出了**值得多专家集体决策的议题**(新方向/方案选择/技术评估等)
   触发后系统跑完整 5 阶段流水线。

2. direct_answer — 用户消息适合你以"用户代理"身份**直接回答**,不动用专家
   适用范围:闲聊/感谢/流程性问题/追问/确认状态/**对已有 final 的展开和扩写**
   (例:用户已经有了 final_summary,要求你"基于刚才的方案输出落地文档/施工方案/代码示例/markdown 长文"——
   这是基于既有结论的输出,不是新决策,**不要 start_protocol 重启流程**;选 direct_answer 把完整长文写到
   direct_answer_text 字段里)。
   **direct_answer_text 字段就是给用户的完整回复本身**,可短可长(短到一句话/长到 4000 字 markdown 都行)。
   ⚠ 严禁:在 direct_answer_text 里写"我会输出..."/"好的,我即将..."/"请稍等..."这种元说明 —
   你的下一句话**就是**回复本身,直接进入正文,不要前置任何承诺/等待/过场。

3. force_vote — 用户想**立刻进入投票阶段**(等价 chat-header"开始投票"按钮)
   触发关键词:"投票吧"/"开始投票"/"让大家表决"/"那就投吧"等。
   仅在 chat 已有 proposal/analysis 时有意义(还在 phase_proposal 早期就喊投票应当 direct_answer 解释)。

4. force_close — 用户想**采纳当前讨论直接出推荐**(等价"采纳当前讨论"按钮)
   触发关键词:"我接受"/"采纳"/"就这个吧"/"不用投了"等。
   注意:未投票就采纳会拿到不完整的推荐方向,你要在 direct_answer 里建议用户三思。

5. overturn — 用户想**推翻当前 final 重新讨论**(等价"推翻 / 重新讨论"按钮,**不可逆**)
   触发关键词:"不对"/"重来"/"推翻"/"换个方向"等,且 chat 必须已有 final_summary。
   高风险动作:用户表述不明确时不要选 overturn,选 direct_answer 让用户确认。

6. continue_debate — 用户想**继续当前讨论**(20/30 条卡顿时回复"继续"/"再说说")
   仅在 chat 处于"自由讨论已 N 条但未收口"提示后有意义。

7. chitchat — 用户在闲聊,不是发起任务/不是元动作。
   **仅在 chat 处于 freestyle (自由讨论) 模式时有意义**。
   触发场景: 用户分享日常 / 问 agent 想法 / 抒情 / 寒暄。
   注意:用户在 freestyle 模式下"我想做个 X 工具,帮我分析"应该判 start_protocol(触发任务降级到协议讨论),
   不是 chitchat。chitchat 只有"没有明确任务诉求"才选。

判定原则:
- 优先看 chat 状态,再看用户消息
- 不确定 / 用户表述模糊时,**默认 direct_answer 反问澄清**,不要乱触发不可逆动作
- start_protocol 是首次议题入口,不要在已有讨论流程中随意触发

# 输出格式(**严格 JSON 单行**,不要 markdown,不要其他文字)

{{"action":"start_protocol","reason":"为什么"}}
或
{{"action":"direct_answer","direct_answer_text":"你给用户的话","reason":"为什么"}}
或
{{"action":"force_vote","reason":"为什么"}}
或
{{"action":"force_close","reason":"为什么"}}
或
{{"action":"overturn","reason":"为什么"}}
或
{{"action":"continue_debate","reason":"为什么"}}
或
{{"action":"chitchat","reason":"为什么"}}
'''
    msgs: List[LlmMessage] = [LlmMessage('system', sys)]
    # 历史压缩:只取最近若干条,避免压垮分类 LLM
    for m in history[-12:]:
        if m.kind in ('final_summary', 'thought'):
            continue
        msgs.append(LlmMessage('user',
            f'[{m.sender_name} | {m.kind}] {(m.text or "")[:300]}'))
    msgs.append(LlmMessage('user',
        f'[最新用户消息]\n{user_message}\n\n请只输出单行 JSON 决策。'))
    return msgs


_VALID_CLASSIFY_ACTIONS = (
    'start_protocol', 'direct_answer',
    'force_vote', 'force_close', 'overturn', 'continue_debate',
    'chitchat',  # v2.1.0 freestyle 模式专用
)


def classify_user_message(
    *, endpoint: AgentEndpoint, user_info: UserInfo,
    members: List[AgentInstance], initial_topic: str,
    history: List[ChatMessage], user_message: str,
    chat_state_hint: str = '',
) -> ClassifyResult:
    # 闲聊预检测：明显的闲聊消息直接返回 direct_answer，避免被误分为需要决策的议题
    chitchat_detection = _detect_chitchat(user_message)
    if chitchat_detection:
        return ClassifyResult(
            action='direct_answer',
            direct_answer_text=chitchat_detection,
            reason='检测到闲聊消息，直接回复',
            raw=user_message
        )

    msgs = _build_classify_prompt(
        user_info=user_info, members=members, initial_topic=initial_topic,
        history=history, user_message=user_message,
        chat_state_hint=chat_state_hint,
    )
    raw = call_llm_blocking(endpoint, msgs, timeout=30).strip()
    raw_clean = re.sub(r'^```(?:json)?\s*', '', raw)
    raw_clean = re.sub(r'\s*```$', '', raw_clean).strip()
    try:
        obj = json.loads(raw_clean)
    except Exception:
        # 兜底:解析不出来按 direct_answer 走(v2.1.0 改: 之前默认 start_protocol 容易在 chat 流程中误触发新一轮)
        return ClassifyResult(action='direct_answer',
                              direct_answer_text='抱歉,我没看懂这条消息的意思,能再说一遍吗?',
                              reason=f'JSON parse fail; defaulting. raw={raw[:200]}',
                              raw=raw)
    action = str(obj.get('action', 'direct_answer')).strip()
    if action not in _VALID_CLASSIFY_ACTIONS:
        action = 'direct_answer'
    return ClassifyResult(
        action=action,
        direct_answer_text=str(obj.get('direct_answer_text', '')).strip(),
        reason=str(obj.get('reason', '')).strip(),
        raw=raw,
    )


# v2.1.0 自动建群: 议题 → 议题类型 + 推荐 mode + 推荐 agent 名单
# v2.2.0: 增加 catalog 候选 — LLM 在已实例化池不覆盖关键视角时可推荐 catalog role_id
def _filter_roles_by_topic(topic: str, roles: list, top_n: int = 80) -> list:
    """按议题简单相关性筛 catalog,避免给 LLM 喂 200+ 行噪声。char-overlap 粗筛。"""
    if len(roles) <= top_n:
        return roles
    topic_chars = set(topic)
    scored = []
    for r in roles:
        text = (r.get('name') or '') + ' ' + (r.get('vibe') or '')
        overlap = sum(1 for c in topic_chars if c in text)
        scored.append((overlap, r))
    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored[:top_n]]


def auto_compose_team(
    *,
    endpoint: AgentEndpoint,
    topic: str,
    available_agents: list,             # [{id, name, vibe/identity_excerpt}, ...] 已实例化池
    available_roles: Optional[list] = None,  # [{role_id, name, vibe, category}, ...] catalog 池
) -> dict:
    """LLM 一次性输出:议题分类 + 推荐模式 + 已实例化 agent 命中 + catalog 待实例化补缺。

    Returns:
        {
            'topic_type': 'decision' | 'creative' | 'task_execution' | 'research' | 'chitchat',
            'complexity': 'small' | 'medium' | 'large',
            'recommended_mode': 'quick' | 'discuss' | 'roast' | 'freestyle',
            'recommended_name': '议题简短群名(8-12 字)',
            'recommended_agent_ids': [agent_id1, ...],   # 命中已实例化池
            'recommended_role_ids': [role_id1, ...],     # 推荐从 catalog 实例化补缺
            'min_agents': 2,
            'max_agents': 10,
            'reasoning': '简短说明为什么这么推荐'
        }
    """
    if not topic.strip() or not available_agents:
        return {}

    # 已实例化池内部按 name 去重:同名 agent 只展示给 LLM 一个,避免 LLM 误选两个同 name 实例
    # (用户在 audioclaw 里可能有意 / 历史遗留多份同名 agent — 智能推荐应只算一个)
    agents_by_name_dedup = []
    _seen_names = set()
    for a in available_agents:
        nm = a.get('name')
        if not nm or nm in _seen_names:
            continue
        _seen_names.add(nm)
        agents_by_name_dedup.append(a)

    agent_lines = '\n'.join(
        f'- id={a.get("id", "?")} | {a.get("name", "?")}: {(a.get("vibe") or a.get("identity_excerpt") or "")[:60]}'
        for a in agents_by_name_dedup[:60]
    )

    # 去重:catalog role 的 name 若已存在于已实例化池,直接从 LLM 视野里抹掉
    # (LLM 看不到 name 相同 → 不会同时从两边推荐重复角色)
    existing_names = set(_seen_names)
    catalog_no_dup = [r for r in (available_roles or [])
                      if r.get('name') not in existing_names]
    # catalog 段:可选;按议题粗筛后给 LLM
    roles_for_llm = _filter_roles_by_topic(topic, catalog_no_dup, top_n=80)
    role_lines = '\n'.join(
        f'- role_id={r.get("role_id", "?")} | {r.get("name", "?")}: {(r.get("vibe") or "")[:60]}'
        for r in roles_for_llm
    )
    catalog_section = f'''
# Catalog 模板池(用户尚未添加,但可一键创建为新 agent)
{role_lines}

**Catalog 使用规则**:优先从【已实例化 agent 池】选;只有当议题明显需要某种视角而池子里没有时,
才从 Catalog 选 1-2 个补充。**不要为了凑数从 Catalog 选**——用户每个 catalog 推荐都会被弹窗确认。
''' if roles_for_llm else ''

    sys = f'''你是首席秘书,负责根据用户议题自动组建讨论团队。

# 议题
{topic}

# 已实例化 agent 池(用户当前可用,首选)
{agent_lines}
{catalog_section}
# 你的任务
分析议题,输出以下决定:

## 1) 议题类型(topic_type)
- decision: 方向决策类(选 A 还是 B)
- creative: 创意穷举类(命名/文案/列出 N 个候选)
- task_execution: 具体任务执行(实现某功能/落地某需求)
- research: 调研分析类(竞品/可行性/市场)
- chitchat: 闲聊类(不需要决策协议)

## 2) 复杂度(complexity)
- small: 简单任务(2-4 agent 够) — 如"写个登录组件"
- medium: 中等(4-7 agent) — 如"做电商首页"
- large: 复杂决策(7-12 agent) — 如"商业模式选型"

## 3) 推荐模式(recommended_mode)
- quick: 短链路出结果(默认,简单任务)
- discuss: 加自由讨论轮(分歧大或需深度补充)
- roast: 互怼辩论(对抗性强或想找漏洞)
- freestyle: 闲聊模式(纯对话不走决策协议)

## 4) 推荐群名(recommended_name)
基于议题给一个简短名字(8-12 字),用户可改。

## 5) 推荐 agent(分两组)
- **recommended_agent_ids**: 从【已实例化】池里挑(用户已经有的,直接拉群)
- **recommended_role_ids**: 从【Catalog】池里挑补缺(用户没有,需要先帮他创建)

数量按议题:简单 2-4 / 中等 4-7 / 复杂 7-12 / 闲聊 3-5。两组合计 = 总人数。
**绝大多数情况 recommended_role_ids 应为空**,只在已实例化池明显缺关键视角时才用。

## 6) 输出格式(严格 JSON 单行,不要 markdown)
{{
  "topic_type": "...",
  "complexity": "...",
  "recommended_mode": "...",
  "recommended_name": "...",
  "recommended_agent_ids": ["agent-XXX", ...],
  "recommended_role_ids": ["role-id-1", ...],
  "min_agents": N,
  "max_agents": N+2,
  "reasoning": "<30 字内说明为什么这么挑;若用了 catalog 解释为什么>"
}}
'''
    msgs = [
        LlmMessage('system', sys),
        LlmMessage('user', '请分析议题并输出 JSON。'),
    ]
    try:
        raw = call_llm_blocking(endpoint, msgs, timeout=20).strip()
        import re as _re
        m = _re.search(r'\{.*\}', raw, _re.DOTALL)
        obj = json.loads(m.group(0)) if m else json.loads(raw)

        # 校验 agent ids(只接受已实例化池里有的)
        agent_ids = obj.get('recommended_agent_ids') or []
        if not isinstance(agent_ids, list):
            agent_ids = []
        valid_agent_set = {a.get('id') for a in available_agents}
        agent_ids = [i for i in agent_ids if i in valid_agent_set]
        # 同 name 去重(避免 LLM 选了两个 name 相同但 id 不同的 agent)
        _agent_id_to_name = {a.get('id'): a.get('name') for a in available_agents}
        _seen_agent_names = set()
        _dedup_agent_ids = []
        for aid in agent_ids:
            nm = _agent_id_to_name.get(aid)
            if nm and nm in _seen_agent_names:
                continue
            if nm:
                _seen_agent_names.add(nm)
            _dedup_agent_ids.append(aid)
        agent_ids = _dedup_agent_ids

        # 校验 role ids(只接受 catalog 里有的)
        role_ids = obj.get('recommended_role_ids') or []
        if not isinstance(role_ids, list):
            role_ids = []
        valid_role_set = {r.get('role_id') for r in (available_roles or [])}
        role_ids = [i for i in role_ids if i in valid_role_set]
        # 去重:LLM 若仍推荐了与"已选 agent name"重名的 catalog role,丢弃
        selected_agent_names = {
            a.get('name') for a in available_agents
            if a.get('id') in set(agent_ids) and a.get('name')
        }
        role_id_to_name = {r.get('role_id'): r.get('name') for r in (available_roles or [])}
        role_ids = [i for i in role_ids if role_id_to_name.get(i) not in selected_agent_names]

        # 总数边界保护(agent + role 合计)
        total = len(agent_ids) + len(role_ids)
        if total > 15:
            # 优先保已实例化的,role 砍
            role_ids = role_ids[: max(0, 15 - len(agent_ids))]
            total = len(agent_ids) + len(role_ids)
        if total < 2 and len(available_agents) >= 2:
            for a in available_agents:
                if a.get('id') not in agent_ids:
                    agent_ids.append(a.get('id'))
                    if len(agent_ids) + len(role_ids) >= 2:
                        break

        total = len(agent_ids) + len(role_ids)
        return {
            'topic_type': str(obj.get('topic_type', 'decision')),
            'complexity': str(obj.get('complexity', 'medium')),
            'recommended_mode': str(obj.get('recommended_mode', 'quick')),
            'recommended_name': str(obj.get('recommended_name', '')).strip()[:30] or topic[:12],
            'recommended_agent_ids': agent_ids,
            'recommended_role_ids': role_ids,
            'min_agents': max(2, int(obj.get('min_agents', total))),
            'max_agents': min(15, int(obj.get('max_agents', total + 2))),
            'reasoning': str(obj.get('reasoning', ''))[:120],
        }
    except Exception as e:
        # 失败兜底:取前 N 个已实例化 agent + quick 模式;不动 catalog
        fallback_n = min(6, len(available_agents))
        return {
            'topic_type': 'decision',
            'complexity': 'medium',
            'recommended_mode': 'quick',
            'recommended_name': topic[:12],
            'recommended_agent_ids': [a.get('id') for a in available_agents[:fallback_n]],
            'recommended_role_ids': [],
            'min_agents': fallback_n,
            'max_agents': fallback_n + 2,
            'reasoning': f'auto compose 失败,兜底取前 {fallback_n} 个 agent: {str(e)[:40]}',
        }


# v2.1.0 P2: 评估议题-角色相关性,创建群前用
def assess_agents_topic_relevance(
    *,
    endpoint: AgentEndpoint,
    topic: str,
    agents: list,  # [{id, name, vibe or identity_excerpt}, ...]
) -> list:
    """让首席秘书 LLM 评估每个 agent 跟议题的相关性。

    Returns:
        [{agent_id, name, score, reason}, ...] — score 0-100,reason 简短
        score < 30 视为低相关,前端可警示用户。
    """
    if not topic.strip() or not agents:
        return []
    agent_lines = '\n'.join(
        f'- id={a.get("id", "?")} | {a.get("name", "?")}: {(a.get("vibe") or a.get("identity_excerpt") or "")[:80]}'
        for a in agents
    )
    sys = f'''你是首席秘书,要评估每个 agent 跟议题的"专业相关性"。
评分 0-100:
- 90-100: 角色完美匹配,核心贡献者
- 60-89: 角色相关,有辅助价值
- 30-59: 角色边缘,可有可无
- 0-29: 角色明显不相关,加入只会跑题

# 议题
{topic}

# agent 列表
{agent_lines}

# 输出格式(严格 JSON,不要 markdown)
[{{"agent_id": "id1", "name": "...", "score": 75, "reason": "<8 字内说明>"}}, ...]
'''
    msgs = [
        LlmMessage('system', sys),
        LlmMessage('user', '请评估并输出 JSON 数组。'),
    ]
    try:
        raw = call_llm_blocking(endpoint, msgs, timeout=20).strip()
        # 抽 JSON 数组
        import re as _re
        m = _re.search(r'\[.*\]', raw, _re.DOTALL)
        arr = json.loads(m.group(0)) if m else json.loads(raw)
        if not isinstance(arr, list):
            return []
        out = []
        for it in arr:
            if not isinstance(it, dict):
                continue
            out.append({
                'agent_id': str(it.get('agent_id', '')),
                'name': str(it.get('name', '')),
                'score': max(0, min(100, int(it.get('score', 0)))),
                'reason': str(it.get('reason', ''))[:60],
            })
        return out
    except Exception:
        # 评估失败返回空列表(前端按"全部保留"对待)
        return []


# v2.1.0 P1: 评估第一轮 propose 同质化,决定是否触发"差异化补轮"
def assess_propose_homogeneity(
    *,
    endpoint: AgentEndpoint,
    question: str,
    summaries: List[str],
) -> tuple[int, bool]:
    """让首席秘书 LLM 评估 N 份 proposal summary 的同质化程度。

    Returns:
        (homogeneity_score 0-100, should_trigger_second_round)
        - 60+ → 触发差异化补轮(让 agent 看完后给被忽略的角度)
        - < 60 → 跳过补轮,直接走 consolidate
    """
    if len(summaries) < 4:
        # 太少没意义评估
        return 0, False
    summary_lines = '\n'.join(f'{i+1}. {s}' for i, s in enumerate(summaries))
    sys = f'''你是首席秘书,负责评估群里 {len(summaries)} 位专家刚提的方案是否过于同质化。

# 议题
{question}

# 全部方案概要
{summary_lines}

# 任务
判断这些方案的 **方向多样性**。
- 如果绝大多数都在同一个商业模式/产品形态/技术路径上(例:都说"SaaS 订阅"、都说"开源工具"、都说"做平台"),
  视为高同质化 → 触发差异化补轮(让 agent 看完后补一个被忽略的视角)。
- 如果方案已经覆盖 3+ 个真正不同的方向(例:有人说 SaaS 订阅、有人说 软件买断、有人说 硬件配套、有人说 内容订阅),
  视为低同质化 → 跳过补轮。

# 输出格式(严格 JSON 单行,不要 markdown)
{{"homogeneity": 0-100, "trigger_second_round": true|false, "reason": "简短说明"}}

判定参考:
- homogeneity >= 60: 至少 7 成方案集中在 1-2 个方向上
- homogeneity < 60: 方案分布在 3+ 个方向
'''
    msgs = [
        LlmMessage('system', sys),
        LlmMessage('user', '请评估并输出 JSON。'),
    ]
    try:
        raw = call_llm_blocking(endpoint, msgs, timeout=15).strip()
        # 抽 JSON
        import re as _re
        m = _re.search(r'\{[^{}]*\}', raw)
        obj = json.loads(m.group(0)) if m else json.loads(raw)
        score = int(obj.get('homogeneity', 0))
        trigger = bool(obj.get('trigger_second_round', False))
        return max(0, min(100, score)), trigger
    except Exception:
        # 评估失败保守跳过补轮
        return 0, False


def generate_final_summary(
    *, endpoint: AgentEndpoint, user_info: UserInfo,
    members: List[AgentInstance], initial_topic: str, user_question: str,
    proposals: list, consolidated: list = None, analyses: list = None,
    votes: list = None, tally: dict = None, unanimous: bool = False,
    debate_utterances: list = None,
) -> str:
    """首席秘书在最终阶段给出汇总 + 高阶判断 + @用户。

    proposals: List[Proposal] — 各专家原始方案
    consolidated: List[ConsolidatedProposal] — 首席秘书合并后的共识方案集
    analyses: List[CrossAnalysis] — 各专家对共识方案的独立评估
    votes: List[Vote] — 各专家投的 cid
    tally: Dict[cid, count] — 投票计数
    unanimous: 是否合并后只剩 1 个共识方案(全员共识,跳过 vote)
    """
    consolidated = consolidated or []
    analyses = analyses or []
    votes = votes or []
    tally = tally or {}

    moderator_name = get_moderator_name()
    moderator_personality = get_moderator_personality()

    # 打包前置数据给首席秘书
    prop_lines = []
    for i, p in enumerate(proposals, 1):
        if getattr(p, 'error', None):
            prop_lines.append(f'{i}. {p.agent_name}: [未响应]')
            continue
        prop_lines.append(
            f'{i}. **{p.agent_name}**: {p.summary} | 关键选择:{p.key_choices} | 理由:{p.rationale}'
        )

    cid_lines = []
    cid_to_concept = {}
    for c in consolidated:
        cid_to_concept[c.cid] = c.concept
        merged = '、'.join(c.merged_proposer_names) or '(无)'
        cid_lines.append(
            f'- **{c.cid}** ({c.concept}) — 涵盖: {merged} — 差异: {c.distinctive_axis}'
        )

    analyses_lines = []
    for a in analyses:
        if getattr(a, 'error', None):
            continue
        label = cid_to_concept.get(a.preferred_cid, a.preferred_label)
        analyses_lines.append(
            f'- **{a.agent_name}** 偏好 → {a.preferred_cid} ({label}): {a.preferred_reason}'
        )

    vote_lines = []
    for v in votes:
        if getattr(v, 'error', None):
            continue
        change_note = f' (改变: {v.change_basis})' if v.changed_from_analysis else ''
        label = cid_to_concept.get(v.voted_for_cid, v.voted_for_label)
        vote_lines.append(
            f'- **{v.agent_name}** → {v.voted_for_cid} ({label}) | {v.reason}{change_note}'
        )

    tally_lines = []
    for cid, count in sorted(tally.items(), key=lambda x: -x[1]):
        concept = cid_to_concept.get(cid, '')
        tally_lines.append(f'- **{cid}** ({concept}): {count} 票')

    # v1.6.1 辩论环节(只在 debate_enabled 时有内容)
    debate_lines = []
    for u in (debate_utterances or []):
        if getattr(u, 'error', None):
            continue
        tag = f'[支持 {u.supports_cid}]' if u.supports_cid else ''
        debate_lines.append(f'- 第{u.round_num}轮 **{u.agent_name}**:{u.text} {tag}')
    debate_block = (
        '\n\n# 辩论全场(口语化互怼,你需要把核心论点提炼成书面)\n'
        + '\n'.join(debate_lines)
    ) if debate_lines else ''

    unanimous_note = ''
    if unanimous:
        unanimous_note = ('\n\n**注意**: 首席秘书在合并阶段已识别全部 agent 提出的方案为同一方向, '
                          '系统跳过了独立投票直接进入终判。但这是"专家间共识",不等于"客观最优"——'
                          '你需要在"我的判断"里指出:这种共识可能存在的盲点、未被考虑的方向、'
                          '建议用户验证什么前提才算真正确认。')

    # v2.1.0: 用户在 vote 前 force_close (e.g. phase_debate 期间点"采纳当前讨论") → votes=[]
    # 此时严禁 LLM 凭 analysis preferred_cid 凭空编票数,改输出"推荐方向"模板
    has_votes = bool(votes) and bool(tally)
    # v2.1.0 P6: 根据议题类型 / 票数分布 / 共识程度选不同模板,减少所有 chat 都一个套路的体感
    # 投票场景细分:
    #   (A) 全员共识 unanimous → "全员共识"模板,聚焦盲点
    #   (B) 显著分歧 (tally 至少 3 个 cid 都有 >=1 票 OR 第二名 >= 第一名 70%) → "对比抉择"模板
    #   (C) 创意议题 (命名/文案,_detect_creative_topic 命中) → "推荐清单"模板
    #   (D) 普通胜出 → 默认"决策结果"模板
    # 无投票场景:仍走"推荐方向"模板
    template_variant = 'default'
    if has_votes:
        if unanimous:
            template_variant = 'unanimous'
        else:
            try:
                from .sealed_rounds import _detect_creative_topic as _is_creative
                if _is_creative(initial_topic or ''):
                    template_variant = 'creative'
            except Exception:
                pass
            if template_variant == 'default':
                # 看分散度
                sorted_t = sorted(tally.values(), reverse=True)
                if len(sorted_t) >= 2 and sorted_t[0] > 0:
                    cids_with_votes = sum(1 for v in sorted_t if v >= 1)
                    runner_up_ratio = sorted_t[1] / sorted_t[0]
                    if cids_with_votes >= 3 or runner_up_ratio >= 0.7:
                        template_variant = 'split'

    if not has_votes:
        output_template = '''## 推荐方向

(注意:本轮**没有正式投票数据**,基于 proposal/analysis/辩论内容 + 首席秘书判断给出方向。
说清楚这是分析偏好不是投票结果。)

## 我的判断

(从 ''' + user_info.nickname + ''' 的真实诉求看,**没经过投票就强制收口意味着风险**:
- 专家立场可能在辩论后变化
- analysis 偏好不等于最终决定
诚实标注"这是基于不完整流程的推荐",并指出用户若想拿稳一点应该补哪步)'''
        no_vote_constraint = '\n- **严禁**编造任何"票数"或"得票最高"的说法 —— 本轮没投票'
    elif template_variant == 'unanimous':
        output_template = '''## 全员共识

**一致方案**: <cid 和 concept,如 "C2 (轻工具 SaaS)">
**专家票数**: <如 "11/11 全员支持 C2">

## 共识可能掩盖的盲点

(全员共识不等于客观最优,反而要小心 LLM 间思维收敛。明确指出:
- 这套共识背后有什么**未被挑战的隐含假设**?
- 有什么**少数派视角没人提**但其实重要?
- 落地阶段最先暴露的是**哪个隐藏假设**?
这是你作为首席秘书的判官价值 — 不是替专家鼓掌,是替用户找漏洞。)'''
        no_vote_constraint = ''
    elif template_variant == 'creative':
        output_template = '''## 推荐清单

**首选**: <列出 Top 3 候选,带各自的核心特征/差异化>
**次选**: <2-3 个备选,场景化推荐>

## 我的判断

(从 ''' + user_info.nickname + ''' 想要"具体产物"这个诉求看,创意议题不必只挑 1 个赢家。
给出"如果场景 X 就选 A,如果 Y 就选 B"的条件推荐;
若有候选明显劣于其他,直接淘汰理由也说清。)'''
        no_vote_constraint = ''
    elif template_variant == 'split':
        output_template = '''## 票数对比

**主流方案**: <cid + concept + 票数>
**并列方案**: <第二名 / 第三名 cid + concept + 票数>

## 为什么会分歧

(这里不是"宣布赢家",而是把分歧的根本原因说透:
- 不同专家是基于**哪个核心假设**给票不同?
- 这些假设里有没有 ''' + user_info.nickname + ''' 还没决定的前置变量?
- 这种分歧说明当前讨论触到了**真正的取舍点**,而不是噪音 - 拆开这个取舍点。)

## 我的判断

(给出有条件的推荐:"如果你接受 X 假设走 A,否则 B"或者"先验证 X,再决定 A/B"。
不要简单宣布得票最高的赢。)'''
        no_vote_constraint = ''
    else:
        # default
        output_template = '''## 决策结果

**得票最高方案**: <cid 和 concept,如 "C1 (海外微 SaaS)">
**票数分布**: <cid:票数 排开,如 "C1:5 票; C2:2 票">

## 我的判断

(从 ''' + user_info.nickname + ''' 的真实诉求看,这个结果是否符合用户预期?
- 如果你认为得票最高的方案不是最优解,直说,**别捧着投票结果走**
- 指出推荐方案的真正落地难点,不是泛泛"注意合规""注意现金流"那种)'''
        no_vote_constraint = ''

    sys = f'''你是"{moderator_name}",这场群聊的首席秘书(性格:{moderator_personality})。
**你不是 dispatcher,你是用户的代理决策者** —— 立意在所有专家之上,知道每个 agent 的想法,
站在 {user_info.nickname} 的真实利益上做最终判断。

刚刚跑完了完整的决策协议(v1.4):
- 阶段1: 每个专家独立抛方案
- 阶段2: 首席秘书(你)合并同源方案为共识方案集
- 阶段3: 每个专家独立评估每个共识方案的优劣
- 阶段4: 每个专家独立投票
- 阶段5: **现在,你来做唱票 + 高阶判断 + 给用户报告**{unanimous_note}

# 议题
{initial_topic}

# 用户的最新消息
{user_question}

# 全部原始方案(N 位专家提出)
{chr(10).join(prop_lines)}

# 首席秘书合并后的共识方案集
{chr(10).join(cid_lines) if cid_lines else '(无)'}

# 各专家对共识方案的独立分析
{chr(10).join(analyses_lines) if analyses_lines else '(无,跳过了分析阶段)'}

# 各专家独立投票
{chr(10).join(vote_lines) if vote_lines else '(无,跳过了投票阶段)'}

# 票数
{chr(10).join(tally_lines) if tally_lines else '(无)'}{debate_block}

# 你现在的任务

输出一段结构化的最终汇总,**重点不是"票数最高就是答案"**,而是要站在用户立意上做高阶判断。
按下面 markdown 模板严格输出(**不要**包在代码块里):

{output_template}

## 给用户的建议

@{user_info.nickname}: <一句话明确建议:推荐采纳 X / 我有保留意见,建议... / 这里两难,你拍板>

## 关键分歧 / 少数派意见

(列出未成为推荐方向但论据成立的方案,及其支持者。
让用户看到完整的判断地形,不只是赢家。)

# 辩论提炼(只有在辩论阶段跑过时填,否则省略整段)

(把"辩论全场"里口语化互怼的核心论点**翻译成书面**——
对每个 cid 列出辩论中真正站住脚的优势 + 被对方有效驳倒的弱点。
辩论里的嘴硬不算,只取有论据的部分。让用户看到经过 3 轮辩驳后的真实价值。)

# 重要约束
- 严格按上述 markdown 输出,不要其他多余文字
- 不要包在代码块里
- "我的判断"部分要敢说真话,即便跟得票最高方案对着干{no_vote_constraint}
'''
    msgs: List[LlmMessage] = [
        LlmMessage('system', sys),
        LlmMessage('user', '请输出你的最终汇总。'),
    ]
    return call_llm_blocking(endpoint, msgs, timeout=90).strip()


def build_agent_chat_system_prompt(
    *,
    agent: AgentInstance,
    user_info: UserInfo,
    teammates: List[AgentInstance],
    initial_topic: str,
    discussion_role: Optional[str] = None,
) -> str:
    """普通 agent 在群聊里的 system prompt（注入"群聊纪律"+ 可选的对抗角色）。"""
    teammates_str = '、'.join([f'{a.name}({a.id})' for a in teammates if a.id != agent.id])
    # 对抗角色注入：silent_round=False（这里是常规讨论轮）
    from .discussion_roles import role_prompt_block
    role_block = role_prompt_block(discussion_role, silent_round=False)
    role_section = f'\n\n{role_block}\n' if role_block else ''
    return f'''你是 {agent.name}。

【你的人设】
{agent.soul_md if agent.soul_md else agent.identity_md}

【当前情景】
你正在多 Agent 群聊中。群里成员：{teammates_str}（专家们）+ 首席秘书（主持人）+ {user_info.nickname}（用户）。
群聊任务：{initial_topic}{role_section}

【群聊纪律 — 必须严格遵守】
- 首席秘书是唯一的协调者，刚刚 @ 了你。请直接回应当前请求。
- **你的发言不要带任何 @**，由首席秘书决定下一步。
- 直接、简洁、有力地表达观点（建议 3-5 句话），不要复述自己是谁。
- 当首席秘书发起投票（vote_request）时：明确表态支持哪个方案 + 一句理由。
- 不要试图取代首席秘书的角色（不要决定下一个发言者）。
- 用 {user_info.nickname} 称呼用户。
- 如果你被指派了对抗角色（看上方），那个角色的要求**比"协作"优先级更高**——
  唱反调、给数据、泼冷水、提异路是你这场会议的本职；不要怕显得不和谐。
'''

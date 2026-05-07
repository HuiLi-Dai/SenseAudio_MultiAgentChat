"""主C 角色的 system prompt + 调度判定 + 投票编排。

主C 不是普通 agent，是 skill 内置的"群聊主持人 + 共识收敛者"。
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
  "say_to_user": "<可选，主C 在群里说的话，会作为消息显示给用户>",
  "reason": "<可选，为何选这个 agent / 为何此时投票>"
}

action 含义：
- route: 路由给某个 agent 或 user，让对方发言
- vote_request: 发起投票，next_speaker=每位成员的 agent_id 列表（用逗号分隔）
- final_summary: 输出最终汇总，instruction 字段是完整的 markdown 汇总文本，next_speaker="user"
- ask_user: 主C 直接 @ 用户求助（卡住、找不到新方向等），next_speaker="user"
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
    say_to_user: str        # 主C 的群内发言（可空）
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
    """让主C 出一次决策（同步、阻塞）。"""
    msgs: List[LlmMessage] = [LlmMessage('system', moderator_system_prompt)]
    # 把历史转成 chat 上下文
    for m in history:
        # 主C 把"所有人说的话"作为 user-role 输入
        speaker = m.sender_name
        if m.kind == 'final_summary':
            continue  # 不重新进入主C 视角（避免影响新决策）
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
            instruction=f'主C 输出非 JSON，已退化为 ask_user。原始输出：\n{raw[:500]}',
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


def build_agent_chat_system_prompt(
    *,
    agent: AgentInstance,
    user_info: UserInfo,
    teammates: List[AgentInstance],
    initial_topic: str,
) -> str:
    """普通 agent 在群聊里的 system prompt（注入"群聊纪律"）。"""
    teammates_str = '、'.join([f'{a.name}({a.id})' for a in teammates if a.id != agent.id])
    return f'''你是 {agent.name}。

【你的人设】
{agent.soul_md if agent.soul_md else agent.identity_md}

【当前情景】
你正在多 Agent 群聊中。群里成员：{teammates_str}（专家们）+ 主C（主持人）+ {user_info.nickname}（用户）。
群聊任务：{initial_topic}

【群聊纪律 — 必须严格遵守】
- 主C 是唯一的协调者，刚刚 @ 了你。请直接回应当前请求。
- **你的发言不要带任何 @**，由主C 决定下一步。
- 直接、简洁、有力地表达观点（建议 3-5 句话），不要复述自己是谁。
- 当主C 发起投票（vote_request）时：明确表态支持哪个方案 + 一句理由。
- 不要试图取代主C 的角色（不要决定下一个发言者）。
- 用 {user_info.nickname} 称呼用户。
'''

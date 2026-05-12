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
    """首席秘书看完用户消息后的分类结果。"""
    action: str  # 'start_protocol' | 'direct_answer'
    direct_answer_text: str = ''  # 仅 direct_answer 时有值
    reason: str = ''
    raw: str = ''


def _build_classify_prompt(
    *, user_info: UserInfo, members: List[AgentInstance],
    initial_topic: str, history: List[ChatMessage], user_message: str,
) -> List[LlmMessage]:
    moderator_name = get_moderator_name()
    members_str = '、'.join([f'{a.name}' for a in members])
    sys = f'''你是"{moderator_name}",这场群聊的首席秘书—— **立意在所有专家之上的决策者**,代替用户主持会议。
群里有这些专家:{members_str}。最初议题:{initial_topic}

你不是 dispatcher,不会指派单个专家依次发言。
当用户消息进来时,你只需要做一个"分类决策":这条消息是不是值得动用全部专家走完整决策协议。

可选 action:

1. start_protocol — 用户提出了**值得多专家集体决策的议题**
   适用:新方案/方向选择/产品决策/技术评估/复杂规划/任何"应该听多人声音"的问题
   **触发后系统会自动跑 5 阶段沉默并发流水线**(抛方案 → 交叉分析 → 沉默投票 → 你做唱票 → 你 @用户),
   你不需要管中间流程。

2. direct_answer — 用户的消息适合你以"用户代理"身份**直接回答**,不动用专家
   适用:闲聊/感谢/流程性问题/对刚才讨论的简短追问/确认状态
   你需要给出一段直接回应用户的话(direct_answer_text 字段)。

判定原则:
- 如果用户的消息是"应该让 N 个专家从不同角度想这件事"那就 start_protocol
- 如果用户的消息只是日常对话或简短确认,你可以代他们回答的就 direct_answer
- 不确定时默认 start_protocol(让多视角介入比缺席更好)

# 输出格式（**严格 JSON 单行**,不要 markdown,不要其他文字）

{{"action":"start_protocol","reason":"为什么"}}
或
{{"action":"direct_answer","direct_answer_text":"你给用户的话","reason":"为什么"}}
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


def classify_user_message(
    *, endpoint: AgentEndpoint, user_info: UserInfo,
    members: List[AgentInstance], initial_topic: str,
    history: List[ChatMessage], user_message: str,
) -> ClassifyResult:
    msgs = _build_classify_prompt(
        user_info=user_info, members=members, initial_topic=initial_topic,
        history=history, user_message=user_message,
    )
    raw = call_llm_blocking(endpoint, msgs, timeout=30).strip()
    raw_clean = re.sub(r'^```(?:json)?\s*', '', raw)
    raw_clean = re.sub(r'\s*```$', '', raw_clean).strip()
    try:
        obj = json.loads(raw_clean)
    except Exception:
        # 兜底:解析不出来按 start_protocol 走(宁可 over-trigger,不少 trigger)
        return ClassifyResult(action='start_protocol',
                              reason=f'JSON parse fail; defaulting. raw={raw[:200]}',
                              raw=raw)
    action = str(obj.get('action', 'start_protocol')).strip()
    if action not in ('start_protocol', 'direct_answer'):
        action = 'start_protocol'
    return ClassifyResult(
        action=action,
        direct_answer_text=str(obj.get('direct_answer_text', '')).strip(),
        reason=str(obj.get('reason', '')).strip(),
        raw=raw,
    )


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

## 决策结果

**得票最高方案**: <cid 和 concept,如 "C1 (海外微 SaaS)">
**票数分布**: <cid:票数 排开>

## 我的判断

(从 {user_info.nickname} 的真实诉求看,这个结果是否符合用户预期?
- 如果有显著平票 / 少数派 holdout,要明确指出
- 如果你认为得票最高的方案不是最优解,直说,**别捧着投票结果走**
- 如果是全员共识(unanimous),要指出"共识可能掩盖的盲点"
这是你作为首席秘书的核心价值 —— 不是统计员,是判官。)

## 给用户的建议

@{user_info.nickname}: <一句话明确建议:推荐采纳 X / 我有保留意见,建议... / 这里两难,你拍板>

## 关键分歧 / 少数派意见

(列出投票中未被多数选上但论据成立的 cid,及其支持者。
让用户看到完整的判断地形,不只是赢家。)

# 辩论提炼(只有在辩论阶段跑过时填,否则省略整段)

(把"辩论全场"里口语化互怼的核心论点**翻译成书面**——
对每个 cid 列出辩论中真正站住脚的优势 + 被对方有效驳倒的弱点。
辩论里的嘴硬不算,只取有论据的部分。让用户看到经过 3 轮辩驳后的真实价值。)

# 重要约束
- 严格按上述 markdown 输出,不要其他多余文字
- 不要包在代码块里
- "我的判断"部分要敢说真话,即便跟得票最高方案对着干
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

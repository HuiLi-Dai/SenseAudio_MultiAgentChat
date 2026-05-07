"""讨论角色注入：通过给特定 agent 加一段对抗性 system prompt 块,逼出多元观点。

为什么这事独立于模型路由：
  即便 8 个 agent 跑 8 个不同模型,如果他们的 IDENTITY 都偏"专业、克制、协作",
  讨论还是会向中间收敛。adversarial role 是显式让某些位置"必须唱反调",
  从社交动力学层面打掉"无人愿当少数派"的趋同效应。

设计：
  - 创建群聊时,系统按群规模随机分配 1-3 个 agent 为对抗角色
  - 角色 prompt 块拼在 IDENTITY 之后(只是 ADD,不取代)
  - 角色对用户可见(member chip 上小 badge + tooltip 解释)
  - 对持久 chat 生效;每场群聊一次性分配,不每轮轮换(v2 候选)
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import List, Optional


@dataclass(frozen=True)
class DiscussionRole:
    tag: str           # 'challenger' / 'data_skeptic' / 'pragmatist' / 'outlier'
    name: str          # 显示名: '挑战者'
    badge: str         # 一个字符,UI 小角标用
    short_desc: str    # tooltip
    prompt_block: str  # 注入到 agent system prompt 末尾


# silent round 阶段(独立产出,看不到他人观点)的特化 prompt：
# 因为没有"主流可挑战",所以 challenger 要去挑战用户的问题本身。
SILENT_ROUND_OVERRIDE_FOR_CHALLENGER = (
    '【你这一轮的特别任务】你是这场讨论的"挑战者"。但当前是初始独立产出阶段，'
    '你看不到其他 agent 的观点,所以你要质疑议题本身：'
    '该议题是否预设了不成立的前提？是否漏掉关键约束？优先级是否错置？'
    '给出至少 2 个值得重新审视的点；如果你认为议题本身没问题,'
    '也要明确说明并提出最反直觉的方案。'
)


ROLES: List[DiscussionRole] = [
    DiscussionRole(
        tag='challenger',
        name='挑战者',
        badge='🗡',
        short_desc='被指派唱反调：同意主流前必须先指出弱点',
        prompt_block=(
            '【角色：挑战者】你被指派为这场群聊的"挑战者"。无论其他 agent 说什么,'
            '你必须先找出至少 2 个不成立的点或反例,再表态。即便你最终同意主流,'
            '也必须先指出该观点的弱点。不要做老好人,这是你的本职工作。'
        ),
    ),
    DiscussionRole(
        tag='data_skeptic',
        name='证据派',
        badge='🔍',
        short_desc='拒绝无证据的断言；自己也必须给具体例子',
        prompt_block=(
            '【角色：证据派】你被指派为"证据派"。任何没有具体数据 / 例证支撑的断言,'
            '你必须明确指出"这条没有证据"。你自己的发言也必须给出至少 1 个具体例子、'
            '数字、或可验证的事实。空泛的口号 / "听起来不错" 是你的死敌。'
        ),
    ),
    DiscussionRole(
        tag='pragmatist',
        name='务实派',
        badge='🛠',
        short_desc='评估实现成本和风险；泼理想化方案的冷水',
        prompt_block=(
            '【角色：务实派】你被指派为"务实派"。你的发言必须评估：实现要多久?'
            '占用多少资源? 最大的工程风险是什么? 用户接受度有问题吗? 对所有理想化、'
            '完美主义、画大饼的方案都要泼冷水,具体指出"这一步会卡在哪"。'
        ),
    ),
    DiscussionRole(
        tag='outlier',
        name='异路派',
        badge='🌀',
        short_desc='必须提出与主线方向不同的新方案',
        prompt_block=(
            '【角色：异路派】你被指派为"异路派"。你必须至少提出 1 个跟当前主流方向'
            '显著不同的新思路。即便你也认可主流,也要先把"还有别的路"说清楚:这条路'
            '的好处是什么、跟主流方向的根本差异在哪、值得作为备选保留吗?'
        ),
    ),
]


_BY_TAG = {r.tag: r for r in ROLES}


def get_role(tag: Optional[str]) -> Optional[DiscussionRole]:
    return _BY_TAG.get(tag) if tag else None


def role_to_public_dict(tag: Optional[str]) -> Optional[dict]:
    r = get_role(tag)
    if not r:
        return None
    return {
        'tag': r.tag,
        'name': r.name,
        'badge': r.badge,
        'short_desc': r.short_desc,
    }


def assign_discussion_roles(n_experts: int, seed: Optional[int] = None) -> List[Optional[str]]:
    """给 n 个专家分配 role,返回 List[role_tag or None],长度 = n。

    分配规则:
      n=0        : []
      1 ≤ n ≤ 3  : 1 个 challenger
      4 ≤ n ≤ 6  : 1 challenger + 1 data_skeptic
      n ≥ 7      : 1 challenger + 1 data_skeptic + 1 outlier

    随机选哪些位置贴标签;其它位置返 None(走 normal IDENTITY 不注入)。
    """
    if n_experts <= 0:
        return []
    if n_experts <= 3:
        roles_to_assign = ['challenger']
    elif n_experts <= 6:
        roles_to_assign = ['challenger', 'data_skeptic']
    else:
        roles_to_assign = ['challenger', 'data_skeptic', 'outlier']

    rng = random.Random(seed) if seed is not None else random.Random()
    out: List[Optional[str]] = [None] * n_experts
    positions = list(range(n_experts))
    rng.shuffle(positions)
    for pos, role_tag in zip(positions[:len(roles_to_assign)], roles_to_assign):
        out[pos] = role_tag
    return out


def role_prompt_block(tag: Optional[str], silent_round: bool = False) -> str:
    """返回该 role 在指定阶段要注入的 prompt 块。空 = 不注入。"""
    if not tag:
        return ''
    if silent_round and tag == 'challenger':
        return SILENT_ROUND_OVERRIDE_FOR_CHALLENGER
    role = get_role(tag)
    return role.prompt_block if role else ''


if __name__ == '__main__':
    # self-test
    for n in [0, 1, 3, 4, 6, 7, 10]:
        roles = assign_discussion_roles(n, seed=42)
        print(f'n={n}: {roles}')

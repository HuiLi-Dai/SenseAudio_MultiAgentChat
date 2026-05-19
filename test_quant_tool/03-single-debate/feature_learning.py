"""Chat 3 单-互怼 → C2 分层学习型量化策略市场 SaaS
特色:用户分层(新手/进阶/专业)+ 教育内容关联策略。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List


class UserTier(str, Enum):
    NOVICE = 'novice'        # 新手:免费策略 + 教程
    INTERMEDIATE = 'intermediate'  # 进阶:订阅基础策略库
    PRO = 'pro'              # 专业:策略市场全开 + API


@dataclass
class CourseStrategy:
    """教育课程 + 关联策略 — 学完 → 解锁该策略试用。"""
    course_id: str
    title: str
    target_tier: UserTier
    related_strategy: str
    completion_unlocks_trial: bool = True


@dataclass
class TieredUser:
    user_id: str
    tier: UserTier
    completed_courses: List[str] = field(default_factory=list)
    unlocked_strategies: List[str] = field(default_factory=list)
    monthly_fee: float = 0.0


TIER_FEE = {
    UserTier.NOVICE: 0.0,
    UserTier.INTERMEDIATE: 19.0,
    UserTier.PRO: 99.0,
}


@dataclass
class LearningPlatform:
    """分层学习 + 策略市场"""
    courses: List[CourseStrategy] = field(default_factory=list)
    users: Dict[str, TieredUser] = field(default_factory=dict)

    def add_course(self, c: CourseStrategy) -> None:
        self.courses.append(c)

    def register(self, user_id: str, tier: UserTier) -> TieredUser:
        u = TieredUser(user_id=user_id, tier=tier, monthly_fee=TIER_FEE[tier])
        self.users[user_id] = u
        return u

    def complete_course(self, user_id: str, course_id: str) -> dict:
        u = self.users.get(user_id)
        c = next((x for x in self.courses if x.course_id == course_id), None)
        if not u or not c:
            return {'ok': False}
        u.completed_courses.append(course_id)
        if c.completion_unlocks_trial:
            u.unlocked_strategies.append(c.related_strategy)
        return {
            'ok': True, 'user': user_id, 'course': c.title,
            'unlocked': c.related_strategy,
            'unlocked_count': len(u.unlocked_strategies),
        }

    def funnel_report(self) -> dict:
        from collections import Counter
        tier_dist = Counter(u.tier.value for u in self.users.values())
        total_mrr = sum(u.monthly_fee for u in self.users.values())
        avg_unlocks = (
            sum(len(u.unlocked_strategies) for u in self.users.values()) / len(self.users)
            if self.users else 0
        )
        # 转化率:新手→进阶
        novice = tier_dist.get('novice', 0)
        paid = tier_dist.get('intermediate', 0) + tier_dist.get('pro', 0)
        conversion = paid / (novice + paid) if (novice + paid) > 0 else 0
        return {
            'total_users': len(self.users),
            'tier_distribution': dict(tier_dist),
            'total_mrr': round(total_mrr, 2),
            'avg_strategies_unlocked': round(avg_unlocks, 2),
            'free_to_paid_conversion': round(conversion * 100, 1),
        }


def demo():
    print('\n── 特色模块:分层学习市场(C2 分层学习型) ──')
    p = LearningPlatform()
    p.add_course(CourseStrategy('C101', '量化入门:双均线原理', UserTier.NOVICE, 'ma_cross'))
    p.add_course(CourseStrategy('C201', 'RSI 与逆向交易', UserTier.INTERMEDIATE, 'rsi_reversal'))
    p.add_course(CourseStrategy('C301', '海龟交易法实战', UserTier.PRO, 'turtle_breakout'))
    # 用户分布
    for i in range(15):
        p.register(f'u_n{i:03d}', UserTier.NOVICE)
    for i in range(8):
        p.register(f'u_i{i:03d}', UserTier.INTERMEDIATE)
    for i in range(3):
        p.register(f'u_p{i:03d}', UserTier.PRO)
    # 部分完成课程
    for i in range(10):
        p.complete_course(f'u_n{i:03d}', 'C101')
    for i in range(6):
        p.complete_course(f'u_i{i:03d}', 'C201')
    for i in range(3):
        p.complete_course(f'u_p{i:03d}', 'C301')
    rep = p.funnel_report()
    print(f'  → 漏斗:{rep["tier_distribution"]}, MRR=${rep["total_mrr"]}, '
          f'人均解锁策略={rep["avg_strategies_unlocked"]}, '
          f'付费转化={rep["free_to_paid_conversion"]}%')

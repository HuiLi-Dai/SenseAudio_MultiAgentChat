"""Chat 6 多-快 → C1 散户订阅制量化 SaaS 与增长运营
特色:增长漏斗 + 留存指标(DAU/MAU/Trial→Paid/Churn)。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Dict, List

import numpy as np


@dataclass
class CohortMetrics:
    cohort_label: str
    sign_ups: int
    activated: int  # 14 天内激活(用过回测/模拟盘 ≥1 次)
    trial_to_paid: int
    paid_active_30d: int
    paid_active_90d: int


@dataclass
class GrowthOps:
    """增长运营指标 + 漏斗 + 群体留存。"""
    daily_signups: List[int] = field(default_factory=list)
    daily_active: List[int] = field(default_factory=list)
    monthly_paid: List[int] = field(default_factory=list)
    cohorts: List[CohortMetrics] = field(default_factory=list)

    def funnel_step(self) -> dict:
        """单期完整漏斗。"""
        if not self.cohorts:
            return {'empty': True}
        latest = self.cohorts[-1]
        s = max(latest.sign_ups, 1)
        return {
            'signup_to_activated': round(latest.activated / s * 100, 1),
            'activated_to_paid': round(
                latest.trial_to_paid / max(latest.activated, 1) * 100, 1
            ),
            'paid_retention_30d': round(
                latest.paid_active_30d / max(latest.trial_to_paid, 1) * 100, 1
            ),
            'paid_retention_90d': round(
                latest.paid_active_90d / max(latest.trial_to_paid, 1) * 100, 1
            ),
        }

    def dau_mau(self) -> float:
        if len(self.daily_active) < 30:
            return 0
        dau = np.mean(self.daily_active[-30:])
        mau = np.sum(self.daily_active[-30:]) / 30 * 30  # rough
        # 更准确做法应该是去重 unique users,这里用近似
        # 用 30 天移动 unique 估算 MAU = sum of distinct days
        # 用 simple ratio: DAU / 总注册量
        return float(dau / max(np.mean(self.daily_active), 1))

    def churn_rate(self) -> float:
        """月流失率:本月开始的付费 - 月末仍付费 / 本月开始的付费。"""
        if not self.cohorts:
            return 0
        latest = self.cohorts[-1]
        if latest.trial_to_paid == 0:
            return 0
        churned = latest.trial_to_paid - latest.paid_active_30d
        return float(churned / latest.trial_to_paid)

    def overview(self) -> dict:
        return {
            'cohorts': len(self.cohorts),
            'latest_signups': self.cohorts[-1].sign_ups if self.cohorts else 0,
            'latest_paid': self.cohorts[-1].trial_to_paid if self.cohorts else 0,
            'churn_30d': round(self.churn_rate() * 100, 1),
            'funnel': self.funnel_step(),
        }


def synth_cohorts(rng: np.random.Generator, n_months: int = 6) -> List[CohortMetrics]:
    """合成几个月的 cohort 数据。"""
    out = []
    base = date.today() - timedelta(days=180)
    for i in range(n_months):
        s = int(800 + 100 * i + rng.normal(0, 50))  # 增长曲线
        activated = int(s * (0.35 + 0.02 * i))      # 激活率慢慢爬
        paid = int(activated * (0.18 + 0.01 * i))   # trial→paid
        retent30 = int(paid * (0.80 + 0.01 * i))    # 30d 留存
        retent90 = int(paid * (0.55 + 0.01 * i))    # 90d 留存
        out.append(CohortMetrics(
            cohort_label=(base + timedelta(days=30 * i)).strftime('%Y-%m'),
            sign_ups=s, activated=activated, trial_to_paid=paid,
            paid_active_30d=retent30, paid_active_90d=retent90,
        ))
    return out


def demo():
    print('\n── 特色模块:增长漏斗与留存(C1 散户 SaaS 增长运营) ──')
    rng = np.random.default_rng(42)
    growth = GrowthOps()
    growth.cohorts = synth_cohorts(rng, 6)
    # 编辑 daily_active 假数据
    growth.daily_active = [int(200 + 5 * i + rng.normal(0, 20)) for i in range(120)]
    # 每月 cohort 报告
    for c in growth.cohorts:
        conv = c.trial_to_paid / max(c.sign_ups, 1) * 100
        print(f'  cohort {c.cohort_label}: 注册 {c.sign_ups} → 激活 {c.activated} → 付费 {c.trial_to_paid} ({conv:.1f}%) → 30d 留存 {c.paid_active_30d}')
    rep = growth.overview()
    print(f'  → 最近月份漏斗: {rep["funnel"]}')
    print(f'  → 30 日流失率: {rep["churn_30d"]}%')

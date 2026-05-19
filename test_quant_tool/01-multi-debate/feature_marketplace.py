"""Chat 1 多-互怼 → C2 量化工作台 SaaS + 策略市场
特色:策略市场 + 模拟订阅抽佣。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List


@dataclass
class Strategy:
    id: str
    name: str
    author: str
    price_monthly: float  # 月订阅价(USD)
    annual_return_simulated: float = 0.0  # 历史回测年化
    subscribers: int = 0
    visibility: str = 'public'  # public / private / paid


@dataclass
class Marketplace:
    """策略市场:发布、订阅、抽佣。
    平台抽佣比例 20%(可调),作者拿 80%。
    """
    revenue_share_platform: float = 0.20
    listings: List[Strategy] = field(default_factory=list)

    def list_strategy(self, s: Strategy) -> None:
        self.listings.append(s)
        print(f'  [marketplace] 上架 {s.id} "{s.name}" by {s.author} @ ${s.price_monthly}/mo')

    def subscribe(self, user: str, strategy_id: str) -> dict:
        s = next((x for x in self.listings if x.id == strategy_id), None)
        if not s:
            return {'ok': False, 'reason': 'not found'}
        s.subscribers += 1
        # 抽佣
        platform_take = s.price_monthly * self.revenue_share_platform
        author_take = s.price_monthly - platform_take
        return {
            'ok': True, 'strategy': s.name,
            'monthly_charge': s.price_monthly,
            'platform_take': round(platform_take, 2),
            'author_take': round(author_take, 2),
            'user': user,
        }

    def revenue_report(self) -> dict:
        total_mrr = sum(s.price_monthly * s.subscribers for s in self.listings)
        platform_mrr = total_mrr * self.revenue_share_platform
        author_mrr = total_mrr - platform_mrr
        return {
            'total_subscribers': sum(s.subscribers for s in self.listings),
            'total_mrr': round(total_mrr, 2),
            'platform_mrr': round(platform_mrr, 2),
            'author_mrr': round(author_mrr, 2),
            'top_strategy': max(self.listings, key=lambda s: s.subscribers).name if self.listings else None,
        }


def demo():
    print('\n── 特色模块:策略市场(C2 量化工作台 SaaS + 策略市场) ──')
    mp = Marketplace(revenue_share_platform=0.20)
    mp.list_strategy(Strategy('S001', '稳健双均线 BTC', 'alice', 29.0, 0.18))
    mp.list_strategy(Strategy('S002', 'RSI 反转 AAPL', 'bob',   19.0, 0.12))
    mp.list_strategy(Strategy('S003', '激进动量加密', 'carol', 49.0, 0.35))
    # 模拟订阅
    for user in ['u_001', 'u_002', 'u_003', 'u_004', 'u_005']:
        r = mp.subscribe(user, 'S001')
    for user in ['u_006', 'u_007']:
        r = mp.subscribe(user, 'S003')
    rep = mp.revenue_report()
    print(f'  → MRR 报告: 订阅总数={rep["total_subscribers"]}, 总 MRR=${rep["total_mrr"]}, 平台抽佣=${rep["platform_mrr"]}, 作者分成=${rep["author_mrr"]}')
    print(f'  → 最热策略: {rep["top_strategy"]}')

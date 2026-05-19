"""Chat 2 单-研讨 → C2 B 端策略工厂 SaaS
特色:B 端机构白标 + 多租户隔离。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List


@dataclass
class Tenant:
    """企业租户(机构客户)。"""
    id: str
    name: str
    branding_name: str  # 白标显示名
    license_seats: int  # 席位数
    licensed_strategies: List[str] = field(default_factory=list)
    seat_usage: int = 0
    arr_usd: float = 0.0  # 年合同价


@dataclass
class B2BWorkspace:
    """B 端工作台:多租户 + 白标 + 席位制。"""
    tenants: Dict[str, Tenant] = field(default_factory=dict)
    # 标准定价:基础席位 + 策略包附加
    base_seat_price_yearly: float = 2400.0  # $200/mo/seat
    strategy_pack_price_yearly: float = 5000.0

    def onboard_tenant(self, tenant_id: str, name: str, branding: str,
                       seats: int, strategy_packs: int = 0) -> Tenant:
        arr = seats * self.base_seat_price_yearly + strategy_packs * self.strategy_pack_price_yearly
        t = Tenant(
            id=tenant_id, name=name, branding_name=branding,
            license_seats=seats, arr_usd=arr,
        )
        self.tenants[tenant_id] = t
        print(f'  [b2b] 接入租户 {name}(白标=「{branding}」) 席位 {seats},'
              f' ARR ${arr:,.0f}')
        return t

    def assign_strategy(self, tenant_id: str, strategy_id: str) -> bool:
        t = self.tenants.get(tenant_id)
        if not t:
            return False
        t.licensed_strategies.append(strategy_id)
        return True

    def revenue_report(self) -> dict:
        total_arr = sum(t.arr_usd for t in self.tenants.values())
        total_seats = sum(t.license_seats for t in self.tenants.values())
        avg_arr_per_tenant = total_arr / len(self.tenants) if self.tenants else 0
        return {
            'tenants': len(self.tenants),
            'total_seats': total_seats,
            'total_arr': round(total_arr, 2),
            'avg_arr_per_tenant': round(avg_arr_per_tenant, 2),
            'arr_to_mrr': round(total_arr / 12, 2),
        }


def demo():
    print('\n── 特色模块:B 端策略工厂(C2 B 端 SaaS) ──')
    ws = B2BWorkspace()
    ws.onboard_tenant('T001', '中信量化部', '中信智策', seats=10, strategy_packs=2)
    ws.onboard_tenant('T002', '华泰资管', 'HT-Alpha', seats=25, strategy_packs=3)
    ws.onboard_tenant('T003', 'Quant Lab 私募', 'Quant Lab Pro', seats=5, strategy_packs=1)
    for tid in ('T001', 'T002', 'T003'):
        ws.assign_strategy(tid, 'ma_cross')
        ws.assign_strategy(tid, 'turtle_breakout')
    rep = ws.revenue_report()
    print(f'  → ARR 报告: {rep["tenants"]} 租户/{rep["total_seats"]} 席位,总 ARR ${rep["total_arr"]:,.0f}, MRR ${rep["arr_to_mrr"]:,.0f}, 平均客单价 ${rep["avg_arr_per_tenant"]:,.0f}')

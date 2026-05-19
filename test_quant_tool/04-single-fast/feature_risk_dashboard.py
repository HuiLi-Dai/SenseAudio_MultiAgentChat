"""Chat 4 单-快 → C1 量化策略研究与风控 SaaS
特色:组合风险看板 — VaR / 波动率 / 相关性 / 仓位集中度。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List

import numpy as np
import pandas as pd


@dataclass
class Position:
    symbol: str
    weight: float  # 权重 0-1
    notional_usd: float


def compute_portfolio_metrics(
    market: Dict[str, pd.DataFrame], positions: List[Position],
    confidence: float = 0.95,
) -> dict:
    """组合层风险指标。

    market: {symbol: df with 'close'}
    positions: 权重列表
    """
    # 取共同时间索引
    sym_to_ret = {}
    for p in positions:
        df = market.get(p.symbol)
        if df is None or p.weight == 0:
            continue
        sym_to_ret[p.symbol] = df['close'].pct_change().dropna()
    if not sym_to_ret:
        return {'error': 'no valid positions'}
    ret_df = pd.DataFrame(sym_to_ret).dropna()

    # 组合日收益率
    weights = np.array([p.weight for p in positions if p.symbol in sym_to_ret])
    weights = weights / weights.sum()
    portfolio_ret = ret_df @ weights

    # 1. 历史 VaR (95%)
    var_95 = float(np.percentile(portfolio_ret, (1 - confidence) * 100))

    # 2. 组合年化波动率
    daily_vol = float(portfolio_ret.std())
    annual_vol = daily_vol * np.sqrt(252)

    # 3. 资产相关性矩阵 (用最大相关性作为集中度)
    corr_mat = ret_df.corr()
    if len(corr_mat) > 1:
        # 去掉对角再取最大
        masked = corr_mat.where(~np.eye(len(corr_mat), dtype=bool))
        max_corr = float(masked.max().max())
    else:
        max_corr = 1.0

    # 4. 仓位集中度 HHI
    hhi = float((weights ** 2).sum())  # 0-1, 1 = 全押单一资产

    # 5. 年化收益率
    annual_ret = float(portfolio_ret.mean() * 252)

    # 6. Beta 与 SPY (如 SPY 在组合或市场)
    beta_to_spy = None
    if 'SPY' in market:
        spy_ret = market['SPY']['close'].pct_change().dropna()
        common = pd.DataFrame({'p': portfolio_ret, 'spy': spy_ret}).dropna()
        if len(common) > 30 and common['spy'].var() > 0:
            beta_to_spy = float(common['p'].cov(common['spy']) / common['spy'].var())

    return {
        'positions': [(p.symbol, p.weight) for p in positions],
        'annual_return_pct': round(annual_ret * 100, 2),
        'annual_vol_pct': round(annual_vol * 100, 2),
        'var_95_daily_pct': round(var_95 * 100, 2),
        'max_pairwise_corr': round(max_corr, 3),
        'concentration_hhi': round(hhi, 3),
        'beta_to_spy': round(beta_to_spy, 3) if beta_to_spy is not None else None,
    }


def risk_alerts(metrics: dict) -> list[str]:
    alerts = []
    if metrics.get('annual_vol_pct', 0) > 35:
        alerts.append(f"⚠ 组合年化波动率 {metrics['annual_vol_pct']}% 偏高(>35%)")
    if metrics.get('var_95_daily_pct', 0) < -3:
        alerts.append(f"⚠ 95% VaR(日) {metrics['var_95_daily_pct']}% 单日潜亏过大")
    if metrics.get('max_pairwise_corr', 0) > 0.85:
        alerts.append(f"⚠ 资产相关性 {metrics['max_pairwise_corr']} 过高,分散度低")
    if metrics.get('concentration_hhi', 0) > 0.5:
        alerts.append(f"⚠ 仓位集中度 HHI {metrics['concentration_hhi']} 过高(<0.5 较分散)")
    if not alerts:
        alerts.append('✓ 组合风险指标在阈值内')
    return alerts


def demo(market: Dict[str, pd.DataFrame]):
    print('\n── 特色模块:组合风险看板(C1 量化研究与风控 SaaS) ──')
    positions = [
        Position('BTC', 0.4, 40_000),
        Position('AAPL', 0.3, 30_000),
        Position('SPY', 0.3, 30_000),
    ]
    m = compute_portfolio_metrics(market, positions)
    print(f'  → 持仓 BTC 40% / AAPL 30% / SPY 30%')
    print(f'  → 年化收益: {m["annual_return_pct"]}%  年化波动: {m["annual_vol_pct"]}%')
    print(f'  → 95% VaR(日): {m["var_95_daily_pct"]}%')
    print(f'  → 资产最大相关性: {m["max_pairwise_corr"]}  集中度 HHI: {m["concentration_hhi"]}')
    if m['beta_to_spy'] is not None:
        print(f'  → 对 SPY 的 Beta: {m["beta_to_spy"]}')
    print('  → 风险预警:')
    for a in risk_alerts(m):
        print(f'    {a}')

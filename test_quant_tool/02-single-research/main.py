#!/usr/bin/env python3
"""02-single-research / Chat 2 单-研讨 → C2 B 端策略工厂 SaaS。"""
from __future__ import annotations

import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from common.data import load_market
from common.strategies import REGISTRY
from common.backtest import backtest

from feature_b2b import demo as b2b_demo


CHAT_INFO = '02-single-research · 单模型研讨 · C2 B 端策略工厂 SaaS'


def run_backtest_grid(market, strategies, capital=100_000):
    print('\n── 回测网格:策略 × 资产(B 端机构口径,Cash $100k 测试用) ──')
    print(f'{"策略":<22} {"资产":<6} {"总收益":>10} {"年化":>10} {"夏普":>7} {"回撤":>8} {"笔数":>6}')
    print('-' * 75)
    for sname in strategies:
        spec = REGISTRY[sname]
        for sym, df in market.items():
            sig = spec.fn(df, **spec.default_params)
            r = backtest(df, sig, symbol=sym, strategy_name=sname,
                         initial_capital=capital,
                         stop_loss=spec.stop_loss, take_profit=spec.take_profit)
            print(f'{sname:<22} {sym:<6} {r.total_return*100:+9.2f}% '
                  f'{r.annual_return*100:+9.2f}% {r.sharpe:>7.2f} '
                  f'{r.max_drawdown*100:>7.2f}% {r.trade_count:>6}')


def main():
    print('=' * 75)
    print(f'  {CHAT_INFO}')
    print('=' * 75)
    market = load_market(['BTC', 'AAPL', 'SPY'], days=300)
    print(f'\n数据准备: {", ".join(f"{s}({len(d)}d)" for s, d in market.items())}')
    # B 端方案更偏重稳健,选 2 个低回撤策略
    run_backtest_grid(market, ['ma_cross', 'rsi_reversal'])
    b2b_demo()
    print('\n✓ 全流程跑通')


if __name__ == '__main__':
    main()

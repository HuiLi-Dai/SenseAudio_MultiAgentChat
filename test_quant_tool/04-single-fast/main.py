#!/usr/bin/env python3
"""04-single-fast / Chat 4 单-快 → C1 量化策略研究与风控 SaaS。"""
from __future__ import annotations

import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from common.data import load_market
from common.strategies import REGISTRY
from common.backtest import backtest

from feature_risk_dashboard import demo as risk_demo


CHAT_INFO = '04-single-fast · 单模型快速 · C1 量化策略研究与风控 SaaS'


def run_backtest_grid(market, strategies, capital=100_000):
    print('\n── 回测网格:策略 × 资产(研究+风控 SaaS 卖点 = 多策略稳健) ──')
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
    run_backtest_grid(market, ['ma_cross', 'rsi_reversal', 'bollinger_breakout',
                                'macd_trend', 'momentum'])
    # 风控特色
    risk_demo(market)
    print('\n✓ 全流程跑通')


if __name__ == '__main__':
    main()

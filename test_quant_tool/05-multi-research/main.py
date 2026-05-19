#!/usr/bin/env python3
"""05-multi-research / Chat 5 多-研讨 → C4 合规量化 IDE 工作台。"""
from __future__ import annotations

import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from common.data import load_market
from common.strategies import REGISTRY
from common.backtest import backtest

from feature_strategy_ide import demo as ide_demo


CHAT_INFO = '05-multi-research · 多模型研讨 · C4 合规量化 IDE 工作台'


def run_backtest_grid(market, strategies, capital=100_000):
    print('\n── 回测网格:策略 × 资产(IDE 工作台主力 — 用户可自由编辑) ──')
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
    run_backtest_grid(market, ['bollinger_breakout', 'macd_trend', 'momentum'])
    # IDE 特色 — 用户自定义策略沙箱
    ide_demo(market)
    print('\n✓ 全流程跑通')


if __name__ == '__main__':
    main()

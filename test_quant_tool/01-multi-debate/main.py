#!/usr/bin/env python3
"""01-multi-debate / Chat 1 多-互怼 → C2 量化工作台 SaaS + 策略市场。

入口:
    cd ../  # 切到 test_quant_tool/
    python -m 01-multi-debate.main      # 不行,目录不能 -.
    PYTHONPATH=. python 01-multi-debate/main.py

或在本目录直接:
    PYTHONPATH=$(cd .. && pwd) python main.py
"""
from __future__ import annotations

import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from common.data import load_market
from common.strategies import REGISTRY, list_strategies
from common.backtest import backtest

from feature_marketplace import demo as marketplace_demo


CHAT_INFO = '01-multi-debate · 多-互怼模式 · C2 量化工作台 SaaS + 策略市场'


def run_backtest_grid(market, strategies, capital=100_000):
    """对每个 (策略 × 资产) 组合跑回测。"""
    print('\n── 回测网格:策略 × 资产 ──')
    print(f'{"策略":<22} {"资产":<6} {"总收益":>10} {"年化":>10} {"夏普":>7} {"回撤":>8} {"笔数":>6}')
    print('-' * 75)
    results = []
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
            results.append(r)
    return results


def main():
    print('=' * 75)
    print(f'  {CHAT_INFO}')
    print('=' * 75)
    # 1. 拉数据
    market = load_market(['BTC', 'AAPL', 'SPY'], days=300)
    print(f'\n数据准备: {", ".join(f"{s}({len(d)}d)" for s, d in market.items())}')
    # 2. 跑回测网格
    run_backtest_grid(market, ['ma_cross', 'rsi_reversal', 'macd_trend'])
    # 3. 特色模块 — 策略市场
    marketplace_demo()
    print('\n✓ 全流程跑通')


if __name__ == '__main__':
    main()

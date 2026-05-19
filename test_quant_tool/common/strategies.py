"""5 个内置策略 — 每个返回 -1/0/+1 的目标仓位序列。

策略签名: strategy_fn(df: pd.DataFrame, **params) -> pd.Series (index 同 df, 值 -1/0/1)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd


@dataclass
class StrategySpec:
    name: str
    fn: Callable
    desc: str
    default_params: dict
    stop_loss: float = 0.05  # 5% 止损
    take_profit: float = 0.15  # 15% 止盈


# 1. 双均线穿越
def ma_cross(df: pd.DataFrame, fast: int = 10, slow: int = 30) -> pd.Series:
    fast_ma = df['close'].rolling(fast).mean()
    slow_ma = df['close'].rolling(slow).mean()
    sig = pd.Series(0, index=df.index, dtype=int)
    sig[fast_ma > slow_ma] = 1
    sig[fast_ma < slow_ma] = -1
    return sig


# 2. RSI 反转
def rsi_reversal(df: pd.DataFrame, period: int = 14,
                 lower: float = 30, upper: float = 70) -> pd.Series:
    delta = df['close'].diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - 100 / (1 + rs)
    sig = pd.Series(0, index=df.index, dtype=int)
    sig[rsi < lower] = 1  # 超卖 → 看多
    sig[rsi > upper] = -1  # 超买 → 看空
    return sig.fillna(0).astype(int)


# 3. 布林带突破
def bollinger_breakout(df: pd.DataFrame, period: int = 20, k: float = 2.0) -> pd.Series:
    mid = df['close'].rolling(period).mean()
    std = df['close'].rolling(period).std()
    upper = mid + k * std
    lower = mid - k * std
    sig = pd.Series(0, index=df.index, dtype=int)
    sig[df['close'] > upper] = 1  # 突破上轨 → 趋势跟随
    sig[df['close'] < lower] = -1
    return sig


# 4. MACD 趋势跟随
def macd_trend(df: pd.DataFrame, fast: int = 12, slow: int = 26, sig_period: int = 9) -> pd.Series:
    ema_fast = df['close'].ewm(span=fast, adjust=False).mean()
    ema_slow = df['close'].ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=sig_period, adjust=False).mean()
    sig = pd.Series(0, index=df.index, dtype=int)
    sig[macd_line > signal_line] = 1
    sig[macd_line < signal_line] = -1
    return sig


# 5. 动量
def momentum(df: pd.DataFrame, lookback: int = 20, threshold: float = 0.03) -> pd.Series:
    ret = df['close'].pct_change(lookback)
    sig = pd.Series(0, index=df.index, dtype=int)
    sig[ret > threshold] = 1
    sig[ret < -threshold] = -1
    return sig.fillna(0).astype(int)


# 6. 海龟交易(突破前 N 日高低点) — bonus 第 6 个
def turtle_breakout(df: pd.DataFrame, donchian: int = 20, exit_donchian: int = 10) -> pd.Series:
    high_n = df['high'].rolling(donchian).max().shift(1)
    low_n = df['low'].rolling(donchian).min().shift(1)
    exit_high = df['high'].rolling(exit_donchian).max().shift(1)
    exit_low = df['low'].rolling(exit_donchian).min().shift(1)
    sig = pd.Series(0, index=df.index, dtype=float)
    pos = 0
    for i in range(len(df)):
        c = df['close'].iloc[i]
        if pos == 0:
            if c > (high_n.iloc[i] or np.inf):
                pos = 1
            elif c < (low_n.iloc[i] or -np.inf):
                pos = -1
        elif pos == 1 and c < (exit_low.iloc[i] or -np.inf):
            pos = 0
        elif pos == -1 and c > (exit_high.iloc[i] or np.inf):
            pos = 0
        sig.iloc[i] = pos
    return sig.astype(int)


REGISTRY = {
    'ma_cross': StrategySpec(
        'ma_cross', ma_cross,
        '双均线穿越:快线上穿慢线→多,下穿→空',
        {'fast': 10, 'slow': 30},
        stop_loss=0.04, take_profit=0.12,
    ),
    'rsi_reversal': StrategySpec(
        'rsi_reversal', rsi_reversal,
        'RSI 反转:超卖<30 看多,超买>70 看空',
        {'period': 14, 'lower': 30, 'upper': 70},
        stop_loss=0.03, take_profit=0.08,
    ),
    'bollinger_breakout': StrategySpec(
        'bollinger_breakout', bollinger_breakout,
        '布林带突破:破上轨追多,破下轨追空',
        {'period': 20, 'k': 2.0},
        stop_loss=0.05, take_profit=0.15,
    ),
    'macd_trend': StrategySpec(
        'macd_trend', macd_trend,
        'MACD 趋势:DIF 上穿 DEA → 多',
        {'fast': 12, 'slow': 26, 'sig_period': 9},
        stop_loss=0.04, take_profit=0.10,
    ),
    'momentum': StrategySpec(
        'momentum', momentum,
        '动量:N 日收益率 > 阈值 → 多',
        {'lookback': 20, 'threshold': 0.03},
        stop_loss=0.05, take_profit=0.15,
    ),
    'turtle_breakout': StrategySpec(
        'turtle_breakout', turtle_breakout,
        '海龟突破:破 20 日高点开多,破 10 日低点平',
        {'donchian': 20, 'exit_donchian': 10},
        stop_loss=0.06, take_profit=0.20,
    ),
}


def list_strategies() -> list[str]:
    return list(REGISTRY.keys())


def get_strategy(name: str) -> StrategySpec:
    if name not in REGISTRY:
        raise KeyError(f'unknown strategy {name}; available: {list_strategies()}')
    return REGISTRY[name]

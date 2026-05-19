"""合成行情数据生成器 — 不依赖网络。
基于 几何布朗运动 + 趋势项 + 周期性噪声,出 OHLCV DataFrame。
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def synth_ohlcv(symbol: str = 'BTC', days: int = 365, seed: int | None = None,
                start_price: float = 100.0, annual_drift: float = 0.15,
                annual_vol: float = 0.40) -> pd.DataFrame:
    """合成日线 OHLCV。

    Args:
        symbol: 资产代码,只用于 DataFrame.attrs。
        days: 多少根日线。
        seed: 随机种子(同 symbol 不同种子 → 重现性)。
        start_price: 起始价格。
        annual_drift: 年化漂移(15% → 牛市偏向)。
        annual_vol: 年化波动率(40% → 加密币级别;股票 ~25%)。
    """
    if seed is None:
        seed = sum(ord(c) for c in symbol) * 7919
    rng = np.random.default_rng(seed)
    dt = 1 / 252  # 一年 252 个交易日近似
    drift = (annual_drift - 0.5 * annual_vol ** 2) * dt
    diffusion = annual_vol * np.sqrt(dt)
    # 日 log return
    log_ret = rng.normal(drift, diffusion, days)
    # 加一点周期性(模拟季节性)
    t = np.arange(days)
    log_ret += 0.0008 * np.sin(2 * np.pi * t / 60)
    # close
    close = start_price * np.exp(np.cumsum(log_ret))
    # high/low 用日内随机范围
    intraday_range = np.abs(rng.normal(0, diffusion * 0.7, days))
    high = close * np.exp(intraday_range)
    low = close * np.exp(-intraday_range)
    # open 取前一日 close ± 小幅 gap
    gap = rng.normal(0, diffusion * 0.3, days)
    open_ = np.concatenate([[start_price], close[:-1] * np.exp(gap[1:])])
    # 保证 OHLC 不破: high >= max(o,c) >= min(o,c) >= low
    hi = np.maximum.reduce([open_, close, high])
    lo = np.minimum.reduce([open_, close, low])
    # 成交量:跟波动同向,有随机
    volume = (1_000_000 + 500_000 * np.abs(log_ret) / diffusion) * (1 + rng.normal(0, 0.2, days))
    volume = np.maximum(volume, 1_000).astype(int)

    end = pd.Timestamp.today().normalize()
    idx = pd.date_range(end=end, periods=days, freq='B')[:days]  # 工作日
    df = pd.DataFrame({
        'open': open_, 'high': hi, 'low': lo, 'close': close,
        'volume': volume,
    }, index=idx)
    df.index.name = 'date'
    df.attrs['symbol'] = symbol
    return df


def load_market(symbols: list[str] | None = None, days: int = 365) -> dict[str, pd.DataFrame]:
    """批量生成多只资产数据。

    默认包含: BTC(加密 高波动)、AAPL(股票)、SPY(指数 低波动)。
    """
    symbols = symbols or ['BTC', 'AAPL', 'SPY']
    profiles = {
        'BTC':  {'start_price': 30000, 'annual_drift': 0.30, 'annual_vol': 0.60},
        'ETH':  {'start_price': 2000,  'annual_drift': 0.25, 'annual_vol': 0.70},
        'AAPL': {'start_price': 170,   'annual_drift': 0.12, 'annual_vol': 0.28},
        'SPY':  {'start_price': 420,   'annual_drift': 0.08, 'annual_vol': 0.16},
        'TSLA': {'start_price': 250,   'annual_drift': 0.10, 'annual_vol': 0.55},
    }
    out = {}
    for s in symbols:
        cfg = profiles.get(s, {'start_price': 100, 'annual_drift': 0.10, 'annual_vol': 0.30})
        out[s] = synth_ohlcv(s, days=days, **cfg)
    return out

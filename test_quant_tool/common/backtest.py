"""轻量事件驱动回测器:接受 OHLCV + 目标仓位序列 → 出 PnL、统计指标。

含止盈止损、手续费、滑点。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd


@dataclass
class BacktestResult:
    symbol: str
    strategy: str
    initial_capital: float
    equity: pd.Series  # 累计净值曲线
    trades: list = field(default_factory=list)
    final_value: float = 0.0
    total_return: float = 0.0
    annual_return: float = 0.0
    sharpe: float = 0.0
    max_drawdown: float = 0.0
    win_rate: float = 0.0
    trade_count: int = 0

    def summary(self) -> str:
        return (
            f'[{self.symbol} / {self.strategy}]\n'
            f'  初始: ${self.initial_capital:,.0f}\n'
            f'  终值: ${self.final_value:,.0f}\n'
            f'  总收益: {self.total_return*100:+.2f}%\n'
            f'  年化收益: {self.annual_return*100:+.2f}%\n'
            f'  夏普(估): {self.sharpe:.2f}\n'
            f'  最大回撤: {self.max_drawdown*100:.2f}%\n'
            f'  交易笔数: {self.trade_count}  胜率: {self.win_rate*100:.1f}%'
        )


def backtest(
    df: pd.DataFrame,
    signal: pd.Series,
    *,
    symbol: str = 'UNKNOWN',
    strategy_name: str = 'unnamed',
    initial_capital: float = 100_000.0,
    fee_bps: float = 5.0,        # 单边 5 bp 手续费 (0.05%)
    slippage_bps: float = 3.0,   # 滑点 3 bp
    stop_loss: Optional[float] = None,  # 例 0.05 = 5%
    take_profit: Optional[float] = None,
    allow_short: bool = True,
) -> BacktestResult:
    """事件驱动回测。

    target_signal: -1/0/+1 序列,代表理想仓位。回测在 close 价位换仓。
    实际持仓考虑止盈止损强制平仓。
    """
    assert len(df) == len(signal), 'signal 长度必须等于 df'
    closes = df['close'].to_numpy()
    highs = df['high'].to_numpy()
    lows = df['low'].to_numpy()
    sig = signal.fillna(0).astype(int).to_numpy()

    cash = initial_capital
    pos = 0          # +1 多 / -1 空 / 0 空仓
    entry_price = 0.0
    shares = 0.0
    fee_rate = fee_bps / 10_000
    slip = slippage_bps / 10_000

    equity = np.zeros(len(df))
    trades = []
    wins = 0
    losses = 0

    def mark_to_market(i):
        if pos == 0:
            return cash
        return cash + shares * closes[i] * pos / abs(pos) if False else cash + (shares * closes[i] if pos == 1 else (entry_price - closes[i]) * shares + entry_price * shares)
        # 上面那行太晦涩;改下面写法:

    def equity_at(i):
        if pos == 0:
            return cash
        if pos == 1:
            return cash + shares * closes[i]
        if pos == -1:
            # 做空:卖出时 cash 增 + entry_price*shares;现在平仓需买回花 closes[i]*shares
            return cash - shares * closes[i]
        return cash

    for i in range(len(df)):
        # 1) 止盈止损先检测(用日内 high/low)
        if pos != 0 and entry_price > 0 and shares > 0:
            close_price = None
            reason = None
            if pos == 1:
                if stop_loss is not None and lows[i] <= entry_price * (1 - stop_loss):
                    close_price = entry_price * (1 - stop_loss); reason = 'SL'
                elif take_profit is not None and highs[i] >= entry_price * (1 + take_profit):
                    close_price = entry_price * (1 + take_profit); reason = 'TP'
            else:  # short
                if stop_loss is not None and highs[i] >= entry_price * (1 + stop_loss):
                    close_price = entry_price * (1 + stop_loss); reason = 'SL'
                elif take_profit is not None and lows[i] <= entry_price * (1 - take_profit):
                    close_price = entry_price * (1 - take_profit); reason = 'TP'
            if close_price is not None:
                # 平仓
                fee = shares * close_price * fee_rate
                if pos == 1:
                    cash += shares * close_price * (1 - slip) - fee
                else:
                    cash -= shares * close_price * (1 + slip) + fee
                pnl = (close_price - entry_price) * pos * shares
                trades.append({
                    'entry_i': entry_i, 'exit_i': i, 'entry': entry_price,
                    'exit': close_price, 'pos': pos, 'pnl': pnl, 'reason': reason,
                })
                if pnl > 0:
                    wins += 1
                else:
                    losses += 1
                pos = 0
                shares = 0
                entry_price = 0.0

        # 2) 信号换仓
        target = sig[i]
        if not allow_short and target == -1:
            target = 0
        if target != pos:
            # 先平旧仓
            if pos != 0 and shares > 0:
                exit_p = closes[i] * (1 - slip) if pos == 1 else closes[i] * (1 + slip)
                fee = shares * closes[i] * fee_rate
                if pos == 1:
                    cash += shares * exit_p - fee
                else:
                    cash -= shares * exit_p + fee
                pnl = (closes[i] - entry_price) * pos * shares
                trades.append({
                    'entry_i': entry_i, 'exit_i': i, 'entry': entry_price,
                    'exit': closes[i], 'pos': pos, 'pnl': pnl, 'reason': 'flip',
                })
                if pnl > 0: wins += 1
                elif pnl < 0: losses += 1
                pos = 0
                shares = 0
            # 再开新仓(target!=0)
            if target != 0:
                # 用当前 cash 全仓
                price_eff = closes[i] * (1 + slip) if target == 1 else closes[i] * (1 - slip)
                if price_eff > 0:
                    shares = max(0.0, (cash / price_eff) * 0.98)  # 留 2% 余量给手续费
                    fee = shares * closes[i] * fee_rate
                    if target == 1:
                        cash -= shares * price_eff + fee
                    else:
                        cash += shares * price_eff - fee
                    pos = target
                    entry_price = closes[i]
                    entry_i = i

        equity[i] = equity_at(i)

    # 收尾:最后一根如果还有仓位平掉
    if pos != 0 and shares > 0:
        last_p = closes[-1]
        if pos == 1:
            cash += shares * last_p * (1 - slip) - shares * last_p * fee_rate
        else:
            cash -= shares * last_p * (1 + slip) + shares * last_p * fee_rate
        pnl = (last_p - entry_price) * pos * shares
        trades.append({
            'entry_i': entry_i, 'exit_i': len(df) - 1, 'entry': entry_price,
            'exit': last_p, 'pos': pos, 'pnl': pnl, 'reason': 'end',
        })
        if pnl > 0: wins += 1
        elif pnl < 0: losses += 1
        equity[-1] = cash

    eq_series = pd.Series(equity, index=df.index)
    final = eq_series.iloc[-1]
    total_ret = (final / initial_capital) - 1

    # 年化收益(252 交易日)
    n = len(df)
    if n > 0 and final > 0:
        annual = (final / initial_capital) ** (252 / n) - 1
    else:
        annual = -1.0

    # 夏普(估):日收益率 / 日波动率 * sqrt(252),无风险率取 0
    daily_ret = eq_series.pct_change().dropna()
    sharpe = float((daily_ret.mean() / daily_ret.std() * np.sqrt(252))
                   if daily_ret.std() > 0 else 0)

    # 最大回撤
    peak = eq_series.cummax()
    drawdown = (peak - eq_series) / peak
    max_dd = float(drawdown.max())

    total_trades = wins + losses
    win_rate = (wins / total_trades) if total_trades > 0 else 0

    return BacktestResult(
        symbol=symbol, strategy=strategy_name, initial_capital=initial_capital,
        equity=eq_series, trades=trades, final_value=float(final),
        total_return=float(total_ret), annual_return=float(annual),
        sharpe=sharpe, max_drawdown=max_dd, win_rate=win_rate,
        trade_count=total_trades,
    )

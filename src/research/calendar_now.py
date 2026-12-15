"""Reconstruct the current paper month of the BTC/ETH calendar study."""

from math import isclose

import numpy as np
import pandas as pd

from .daily_history import SYMBOLS
from .monthly_adaptive import signals
from .monthly_calendar import (PORTFOLIOS, RULES, adaptive_rules, adaptive_signals,
                               allocations, cautious_rules, portfolio)
from .monthly_upside import replay


_PORTFOLIOS = ('balanced', 'dual')
# With the two-month lag, the longest nine-month window ends one full month
# before the current boundary. Include the skipped month in the calendar.
_HISTORY = 1 + max(policy.months for name in _PORTFOLIOS for _, _, policy in PORTFOLIOS[name])


def _window(daily, prices, rates, high, low):
    for frame in (daily, prices, rates):
        if (tuple(frame.columns) != SYMBOLS or frame.empty or
                not isinstance(frame.index, pd.DatetimeIndex) or str(frame.index.tz) != 'UTC'):
            raise ValueError('Expected BTCUSDT, ETHUSDT indexed by UTC')
    if not prices.index.equals(rates.index) or not prices.index.is_monotonic_increasing:
        raise ValueError('Unaligned settlements')
    last = prices.index[-1]
    month = last.normalize().replace(day=1)
    bounds = pd.date_range(end=month, periods=_HISTORY + 1, freq='MS')
    if last != last.floor('8h') or bounds[0] not in prices.index:
        raise ValueError('Insufficient or off-grid settlements')
    if (daily.index[0] > bounds[0] - pd.Timedelta(days=85)
            or daily.index[0] != daily.index[0].normalize()
            or not daily.index.equals(pd.date_range(daily.index[0], last.normalize(), freq='D'))):
        raise ValueError('Incomplete daily opens or volatility warmup')
    high, low = np.asarray(high, dtype=float), np.asarray(low, dtype=float)
    if high.shape != (len(prices) - 1, len(SYMBOLS)) or high.shape != low.shape:
        raise ValueError('Pass only completed 8h extremes')
    offset = prices.index.searchsorted(bounds[0])
    prices, rates = prices.iloc[offset:], rates.iloc[offset:]
    high, low = high[offset:], low[offset:]
    if not prices.index.equals(pd.date_range(bounds[0], last, freq='8h')):
        raise ValueError('Missing settlement')
    if (not np.isfinite(daily.values).all() or (daily.values <= 0).any()
            or not np.isfinite(prices.values).all() or (prices.values <= 0).any()
            or not np.isfinite(high).all() or not np.isfinite(low).all()
            or (low <= 0).any() or (low > prices.values[:-1]).any() or (high < prices.values[:-1]).any()):
        raise ValueError('Invalid open or extremes')
    midnight = prices.iloc[::3]
    if not np.allclose(midnight.values, daily.loc[midnight.index].values, atol=1e-8, rtol=0):
        raise ValueError('Daily and 8h opens disagree')
    return prices, rates, high, low, bounds


def _accounting(inventory, rows):
    """Track average cost separately for each collateral account and asset."""
    previous = np.zeros_like(inventory[0][2])
    entry = np.zeros_like(previous)
    profit, loss, funding = np.zeros((3, len(previous)))
    for price, rate, units, failed in inventory:
        # Funding precedes the rebalance and is charged only on carried size.
        funding -= (previous * price * rate).sum(axis=1)
        old, new = np.abs(previous), np.abs(units)
        retained = np.where(previous * units > 0, np.minimum(old, new), 0.)
        closed = np.sign(previous) * (old - retained) * (price - entry)
        closed[failed] = 0.  # A reserve breach has no modeled execution price.
        profit += np.maximum(closed, 0.).sum(axis=1)
        loss += np.minimum(closed, 0.).sum(axis=1)
        # Reductions preserve basis. Reversals close the old side in full.
        added = np.divide(new - retained, new, out=np.zeros_like(new), where=new > 0)
        entry = np.where(retained > 0, entry + added * (price - entry), price)
        previous = units

    # The replay wipes the entire failed sleeve and never trades it again.
    # Book the remaining collateral once, without inventing a fill at the mark.
    fees = rows[0, :, 2]
    writeoff = np.where(failed, -(1000. + profit + loss + funding - fees), 0.)
    profit += np.maximum(writeoff, 0.)
    loss += np.minimum(writeoff, 0.)
    return entry, profit, loss, funding


def _position_changes(stamps, inventory, shares):
    """Report only changes in the portfolio's weighted, signed holdings."""
    events = []
    previous = np.zeros_like(inventory[0][2])
    for stamp, (price, _, units, failed) in zip(stamps, inventory, strict=True):
        before, after = shares @ previous, shares @ units
        # A failed account carries zero units from this point onward. Its
        # first write-off has no fill, even if other sleeves stay invested.
        wiped = (shares * failed) @ previous
        for i, symbol in enumerate(SYMBOLS):
            old = float(before[i]) if abs(before[i]) > 1e-12 else 0.
            new = float(after[i]) if abs(after[i]) > 1e-12 else 0.
            if isclose(old, new, rel_tol=1e-12, abs_tol=1e-12):
                continue
            if abs(wiped[i]) > 1e-12:
                action = 'writeoff'
            elif not old:
                action = 'open'
            elif not new:
                action = 'close'
            elif old * new < 0:
                action = 'flip'
            else:
                action = 'increase' if abs(new) > abs(old) else 'reduce'
            events.append({'symbol': symbol, 'at_ms': int(stamp.value // 1_000_000),
                           'action': action, 'before': old, 'after': new,
                           'price': None if action == 'writeoff' else float(price[i])})
        previous = units
    return events


def calculate(daily, prices, rates, high, low):
    """Mark each independent 1,000 USDT portfolio at the last known settlement.

    Inputs are UTC open prices (daily and 8h) and funding at the 8h opens.
    No part of the unfinished candle except its opening print is used.
    """
    prices, rates, high, low, bounds = _window(daily, prices, rates, high, low)
    market = prices, rates, high, low, signals(daily, prices.index)
    history = replay(*market, [RULES['base']], bounds)
    original = _mark(market, bounds, history, RULES, _PORTFOLIOS)
    # BASE uses 1.5x in all versions, so its lagged allocation signal is shared.
    capped = _mark(market, bounds, history, cautious_rules(), ('balanced',))
    targets = adaptive_signals(daily, prices.index, market[-1])
    adaptive = _mark((*market[:-1], targets), bounds, history, adaptive_rules(), ('balanced',))
    return {**original, 'cautious': capped['balanced'], 'adaptive': adaptive['balanced']}


def _mark(market, bounds, history, rules, names):
    prices = market[0]
    trace, inventory = [], []
    current = [bounds[-1], prices.index[-1]]
    rows, positions, paused, failed = replay(*market, list(rules.values()), current,
                                             trace=trace, open_end=True, inventory=inventory)
    entry, profits, losses, funding = _accounting(inventory, rows)
    # allocations() applies the original lag and uses only completed BASE
    # returns. The open month occupies the last slot of the calendar.
    base_net = np.r_[history[:, 0, 0], rows[0, 0, 0]]
    marks = prices.iloc[-1].to_numpy()
    result = {}
    for name in names:
        cash = allocations(base_net, PORTFOLIOS[name])[-1:]
        summary, equity, _ = portfolio(trace, rows, cash)
        units = cash[0] @ positions
        # Calendar sleeves share a direction but can have different entry bases.
        basis = cash[0] @ (positions * entry)
        floating = cash[0] @ (positions * (marks - entry))
        value = float(equity[0, -1])
        gross = float(np.abs(units) @ marks)
        gain, loss, carry = (float(cash[0] @ values) for values in (profits, losses, funding))
        realized = gain + loss + carry - float(summary[0, 2])
        unrealized = float(floating.sum())
        np.testing.assert_allclose(1000. + realized + unrealized, value, atol=1e-7, rtol=0.)
        result[name] = {
            'equity': value,
            'balance': 1000. + realized,
            'realized_profit': gain, 'realized_loss': loss,
            'funding': carry, 'realized_net': realized, 'unrealized': unrealized,
            'net': float(summary[0, 0]),
            'fees': float(summary[0, 2]),
            'drawdown_pct': float(summary[0, 1]),
            'gross': gross, 'leverage': gross / value if value > 0 else None,
            'signals': _position_changes(prices.index[prices.index >= current[0]], inventory, cash[0]),
            'positions': [
                {'symbol': symbol, 'units': float(size),
                 'entry_price': float(cost / size) if size else None,
                 'unrealized': float(pnl),
                 'exposure_x': float(abs(size * price) / value) if value > 0 else None,
                 'notional': float(size * price), 'price': float(price)}
                for symbol, size, price, cost, pnl in zip(SYMBOLS, units, marks, basis, floating)
            ],
            'books': [
                {'rule': tag, 'share': float(share),
                 'equity': float(share * (1000. + rows[0, i, 0])),
                 'paused': bool(paused[i]), 'failed': bool(failed[i])}
                for i, (tag, share) in enumerate(zip(rules, cash[0])) if share > 0
            ],
        }
    return result

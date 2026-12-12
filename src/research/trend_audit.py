"""Reprice the frozen weekly trend at each 8h funding boundary."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .daily_history import archive, MONTHS, SYMBOLS
from .daily_trend import fingerprint, load_history, select, SIDE_COST, targets


def settlement_data(folder, first_month='2024-01'):
    prices, rates = {}, {}
    for symbol in SYMBOLS:
        bars, payments = [], []
        for month in MONTHS:
            if month < first_month:
                continue
            bars.append(pd.read_csv(archive(folder, symbol, month, '8h'), header=None, usecols=[0, 1]))
            payments.append(pd.read_csv(archive(folder, symbol, month, 'fundingRate')))
        frame = pd.concat(bars)
        frame = frame[pd.to_numeric(frame[0], errors='coerce').notna()].astype(float)
        frame.index = pd.to_datetime(frame[0].astype('int64'), unit='ms', utc=True)
        prices[symbol] = frame[1]
        history = pd.concat(payments)
        history.index = pd.to_datetime(history.calc_time, unit='ms', utc=True).dt.round('8h')
        rates[symbol] = history.last_funding_rate
    expected = pd.date_range(first_month + '-01', '2026-11-30 16:00', freq='8h', tz='UTC')
    for series in (*prices.values(), *rates.values()):
        if not series.index.equals(expected) or not np.isfinite(series).all():
            raise ValueError('Settlement history incomplete')
    return pd.DataFrame(prices), pd.DataFrame(rates)


def account(prices, rates, signals, start, end, multiplier=1, *, weekday=0):
    stamps = prices.loc[pd.Timestamp(start, tz='UTC'):pd.Timestamp(end, tz='UTC')].index
    quantity = np.zeros(len(prices.columns))
    equity = peak = 1000.
    fees = carry = drawdown = 0.
    journal = []
    for i, stamp in enumerate(stamps):
        current = prices.loc[stamp].to_numpy()
        if i:
            paid = float(quantity @ (current * rates.loc[stamp].to_numpy()))
            equity += float(quantity @ (current - previous)) - paid
            carry -= paid
        previous = current
        if i == len(stamps)-1 or (stamp.weekday() == weekday and stamp.hour == 0):
            desired = np.zeros_like(quantity)
            if i != len(stamps)-1:
                desired = signals.loc[stamp].to_numpy() * equity / current
            traded = float(np.abs(desired-quantity) @ current)
            fee = SIDE_COST * multiplier * traded
            fees += fee
            equity -= fee
            quantity = desired
            journal.append(dict(utc=stamp.isoformat(), equity=equity, fee=fee,
                                quantities=quantity.tolist(), prices=current.tolist()))
        if not np.isfinite(equity) or equity <= 0:
            raise ValueError('Invalid equity')
        peak = max(peak, equity)
        drawdown = max(drawdown, 1-equity/peak)
    return dict(net=equity-1000, balance=equity, costs=fees, funding=carry,
                drawdown_pct=drawdown*100, journal=journal)


def audit(folder, lock):
    if lock['code'] != fingerprint() or lock != select(folder):
        raise ValueError('Selection mismatch')
    daily, _ = load_history(folder, '2026-11')
    prices, rates = settlement_data(folder)
    midnight = prices[prices.index.hour == 0]
    np.testing.assert_allclose(midnight, daily.loc[midnight.index], rtol=0, atol=1e-8)
    chosen = lock['selection']
    signal = targets(daily, chosen['days'], chosen['short'])
    result = {}
    for start, end in [('2024-01-01', '2025-01-01'), ('2025-01-01', '2026-01-01'),
                       ('2024-01-01', '2026-01-01'), ('2026-01-01', '2026-11-30'),
                       ('2024-01-01', '2026-11-30')]:
        cases = {}
        for label, inputs, multiple in [('base', signal, 1), ('stress', signal, 2),
                                        ('long_only', daily*0 + .25, 1)]:
            stats = account(prices, rates, inputs, start, end, multiple)
            if label != 'base' or (start, end) != ('2024-01-01', '2026-11-30'):
                stats.pop('journal')
            cases[label] = stats
        result[start+'/'+end] = cases
    return dict(selection=chosen, symbols=SYMBOLS, equity=1000, fee_per_side=SIDE_COST,
                methodology='UTC boundaries. 8h futures opens proxy funding marks. Monday 00 UTC: 25% signed notional per asset. Separate runs start flat. Forced final exit. Intrabar drawdown and liquidation not modeled.',
                periods=result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('lock', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    report = audit(args.folder, json.loads(args.lock.read_text()))
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf-8')

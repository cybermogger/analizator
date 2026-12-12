"""Low-turnover BTC/ETH research. Run select first, then evaluate the frozen rule."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .daily_history import MONTHS, SYMBOLS
from .signal_policy import ProfitPolicy

POLICY = ProfitPolicy()
SIDE_COST = POLICY.entry_fee + (POLICY.spread + POLICY.slippage) / 2
LOOKBACKS = (20, 50, 100, 200)


def load_history(folder, last_month):
    prices, payments = {}, {}
    for symbol in SYMBOLS:
        rows = {}
        for kind in ('1d', 'fundingRate'):
            parts = []
            for month in MONTHS:
                if month > last_month:
                    break
                path = folder / f'{symbol}-{kind}-{month}.zip'
                if hashlib.sha256(path.read_bytes()).hexdigest() != Path(str(path)+'.CHECKSUM').read_text().strip():
                    raise ValueError(f'Archive changed: {path.name}')
                frame = pd.read_csv(path, header=None, usecols=[0, 1, 2])
                parts.append(frame[pd.to_numeric(frame[0], errors='coerce').notna()].astype(float))
            frame = pd.concat(parts)
            frame.index = pd.to_datetime(frame[0].astype('int64'), unit='ms', utc=True)
            if frame.index.has_duplicates or not frame.index.is_monotonic_increasing:
                raise ValueError(f'Invalid index for {symbol} {kind}')
            rows[kind] = frame
        prices[symbol] = rows['1d'][1]
        rates = rows['fundingRate'][2]
        slots = rates.index.round('8h')
        expected = pd.date_range(prices[symbol].index[0], prices[symbol].index[-1], freq='8h')
        mask = slots <= expected[-1]
        if not slots[mask].equals(expected) or abs(slots.asi8-rates.index.asi8).max() > 60_000_000_000:
            raise ValueError(f'Missing or irregular funding for {symbol}')
        # Settle payments at 08:00, 16:00 and next 00:00 against the previous position.
        payments[symbol] = rates.groupby(slots.ceil('D')).sum()
    price = pd.DataFrame(prices)
    funding = pd.DataFrame(payments).reindex(price.index)
    if not price.index.equals(pd.date_range(pd.Timestamp('2020-01-01', tz='UTC'), price.index[-1], freq='D')):
        raise ValueError('Missing daily bars')
    if not np.isfinite(price).all().all() or (price <= 0).any().any() or not np.isfinite(funding).all().all():
        raise ValueError('Invalid inputs')
    return price, funding


def targets(price, days, short):
    # Yesterday's open is already known when today's simulated order executes.
    past = price.shift(1)
    average = past.rolling(days).mean()
    return np.sign(past - average).clip(lower=-1 if short else 0) * .25


def replay(price, funding, signals, start, end, multiplier=1, journal=False):
    dates = price.loc[start:end].index
    if str(dates[0].date()) != start or str(dates[-1].date()) != end:
        raise ValueError('Incomplete requested window')
    bars = price.loc[dates].to_numpy()
    rates = funding.loc[dates].to_numpy()
    decisions = signals.loc[dates].to_numpy()
    if not np.isfinite(decisions).all():
        raise ValueError('Insufficient signal warmup')
    units = np.zeros(len(price.columns))
    equity = peak = 1000.
    fees = carry = drawdown = 0.
    entries = 0
    ledger = []
    for i, day in enumerate(dates):
        current = bars[i]
        if i:
            payment = -float((units * current) @ rates[i])
            equity += float(units @ (current - bars[i-1])) + payment
            carry += payment
        if equity <= 0:
            raise ValueError('Portfolio depleted')
        if i == len(dates)-1 or day.weekday() == 0:
            desired = np.zeros_like(units) if i == len(dates)-1 else equity * decisions[i] / current
            entries += int(((desired != 0) & (np.sign(desired) != np.sign(units))).sum())
            cost = float(abs(desired-units) @ current) * SIDE_COST * multiplier
            equity -= cost
            fees += cost
            units = desired
        peak = max(peak, equity)
        drawdown = max(drawdown, 1-equity/peak)
        if journal:
            ledger.append(dict(day=str(day.date()), equity=equity, units=units.tolist()))
    result = dict(balance=equity, net=equity-1000, drawdown_pct=100*drawdown, entries=entries,
                  execution_cost=fees, funding_pnl=carry)
    if journal:
        result['daily'] = ledger
    return result


def fingerprint():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def select(folder):
    price, rates = load_history(folder, '2023-12')
    trials = []
    for days in LOOKBACKS:
        for short in (False, True):
            signals = targets(price, days, short)
            results = [replay(price, rates, signals, f'{year}-01-01', f'{year}-12-31', 2)
                       for year in (2021, 2022, 2023)]
            trials.append(dict(days=days, short=short, stress=results,
                               worst=min(row['net'] for row in results)))
    return dict(code=fingerprint(), selection=max(trials, key=lambda row: row['worst']), trials=trials)


def evaluate(folder, lock):
    if lock['code'] != fingerprint() or lock != select(folder):
        raise ValueError('Frozen selection mismatch')
    price, rates = load_history(folder, '2026-11')
    rule = lock['selection']
    signals = targets(price, rule['days'], rule['short'])
    benchmark = price * 0 + .25
    periods = [('2024-01-01', '2026-01-01'), ('2026-01-01', '2026-11-30'),
               ('2024-01-01', '2026-11-30'), ('2024-01-01', '2025-01-01'),
               ('2025-01-01', '2026-01-01')]
    report = {}
    for start, end in periods:
        report[start + '/' + end] = dict(
            base=replay(price, rates, signals, start, end, journal=(start, end) == periods[2]),
            double=replay(price, rates, signals, start, end, 2),
            long_benchmark=replay(price, rates, benchmark, start, end))
    return dict(frozen=lock, periods=report, symbols=SYMBOLS, per_side=SIDE_COST,
                assumptions='Weekly Monday UTC, 25% notional per asset, $1000, funding at daily open proxy, daily drawdown, forced close on final opening price.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--frozen', type=Path)
    args = parser.parse_args()
    result = evaluate(args.folder, json.loads(args.frozen.read_text())) if args.frozen else select(args.folder)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False), encoding='utf-8')

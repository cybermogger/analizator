"""Calendar-month risk overlay. Separate calibration from evaluation."""
import argparse
import hashlib
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .monthly_portfolio import candidates, inputs, month, summary


def controls():
    return list(itertools.product(
        ('previous', 'breakout_3d_every_7d', 'momentum_28d_every_7d',
         'average_42d_every_1d', 'momentum_28d_every_3d'),
        (0.5, 1.), (2., 3., 4.), (.02, .035, .05),
        (.04, .07, .10), (.12, .18), (.04, 1.)))


def prepare(daily, prices, rules):
    names, signals, frequencies = candidates(daily, prices.index)
    vol = np.log(daily.shift(1)).diff().rolling(21).std()
    vol = vol.reindex(prices.index, method='ffill').to_numpy()
    values, intervals, limits = [], [], []
    for label, weight, size, target, loss, take, trail in rules:
        j = names.index(label)
        mix = signals[j] * weight + signals[0] * (1-weight)
        values.append(mix * size * np.minimum(1, target / np.maximum(vol, 1e-8)))
        intervals.append(frequencies[j])
        limits.append((loss, take, trail))
    return np.stack(values), np.array(intervals), np.array(limits)


def trials(daily, prices, rates, rules, bounds, stress=1):
    signals, intervals, limits = prepare(daily, prices, rules)
    return np.stack([month(prices, rates, signals, intervals, start, end,
                           stress=stress, caps=limits)
                     for start, end in zip(bounds, bounds[1:])])


def stats(rows):
    pnl = rows[:, 0]
    return dict(**summary(rows), losses=int((pnl < 0).sum()), flat=int((pnl == 0).sum()),
                at_least_10=int((pnl >= 100).sum()),
                in_band=int(((pnl >= 100) & (pnl <= 200)).sum()),
                above_20=int((pnl > 200).sum()))


def rank(rows):
    # Reward target hits and penalize losses. Cap the contribution of outliers.
    pnl, dd = rows[:, :, 0], rows[:, :, 1]
    utility = np.clip(pnl, -200, 150) + 60*(pnl >= 100) - 40*(pnl < 0)
    return utility.mean(axis=0) - dd.max(axis=0)


def fingerprint():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def calibrate(daily, prices, rates):
    bounds = pd.date_range('2021-01-01', '2024-01-01', freq='MS', tz='UTC')
    rules = controls()
    end = bounds[-1]
    rows = trials(daily.loc[:end], prices.loc[:end], rates.loc[:end], rules, bounds, stress=2)
    score = rank(rows)
    winner = int(np.argmax(score))
    return dict(config=list(rules[winner]), candidates=len(rules), code=fingerprint(),
                training_double_cost=stats(rows[:, winner]), training_end=str(end))


def reference(daily, prices, rates, bounds, size):
    names, signals, frequencies = candidates(daily, prices.index)
    rows = []
    for start, end in zip(bounds, bounds[1:]):
        curves = []
        sides = []
        for j in (0, names.index('breakout_3d_every_7d')):
            curve = []
            sides.append(month(prices, rates, signals[j:j+1], frequencies[j:j+1],
                               start, end, size=size, curve=curve)[0])
            curves.append(curve)
        values = np.r_[1000., np.mean(curves, axis=0)]
        row = np.mean(sides, axis=0)
        row[1] = 100 * np.max(1 - values/np.maximum.accumulate(values))
        rows.append(row)
    return np.array(rows)


def evaluate(daily, prices, rates, lock):
    if lock['code'] != fingerprint() or lock != calibrate(daily, prices, rates):
        raise ValueError('Frozen calibration mismatch')
    bounds = pd.date_range('2024-01-01', '2026-12-01', freq='MS', tz='UTC')
    rule = lock['config']
    variants = [rule, [*rule[:2], 1., *rule[3:]]]
    rows = trials(daily, prices, rates, variants, bounds)
    cases = {'mixed_3x': reference(daily, prices, rates, bounds, 3),
             'mixed_1x': reference(daily, prices, rates, bounds, 1),
             'candidate': rows[:, 0], 'candidate_1x': rows[:, 1],
             'double_cost': trials(daily, prices, rates, [rule], bounds, 2)[:, 0]}
    return dict(frozen=lock, fields=['signal', 'signal_weight', 'size', 'daily_vol_target',
                'loss_trigger', 'profit_trigger', 'trailing_trigger'],
                method='BTC/ETH, independent calendar months starting at 1000 USDT. Target measured at close after funding and costs. Fees and friction 8 bps per side. 8h equity checks, delayed exit at next observation. No liquidation simulation. Prior studies used these dates.',
                summary={name: stats(data) for name, data in cases.items()},
                months=[dict(month=str(day.date())[:7], **{name: dict(net=v[i,0], dd_pct=v[i,1], cost=v[i,2])
                        for name, v in cases.items()}) for i, day in enumerate(bounds[:-1])])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('folder', 'december', 'output'):
        parser.add_argument(arg, type=Path)
    parser.add_argument('--lock', type=Path)
    args = parser.parse_args()
    data = inputs(args.folder, args.december)
    report = evaluate(*data, json.loads(args.lock.read_text())) if args.lock else calibrate(*data)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False))

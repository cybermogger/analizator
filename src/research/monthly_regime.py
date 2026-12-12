"""Retrospective weekly BTC/ETH research. Never connected to order routing."""
import argparse
import json
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd

from .entry_guard import audit_month
from .monthly_portfolio import candidates, inputs, month
from .monthly_stability import stats, rank


def efficiency(past, days):
    path = past.diff().abs().rolling(days).sum()
    return (past.diff(days).abs() / path).mask(path == 0, 0.)


def exposure(base, btc_eff, eth_eff, volatility, direction, center, cutoff):
    """Use mean reversion only in noisy BTC weeks. Fade in as volatility rises."""
    target = base.copy()
    scale = np.clip((volatility - center + .0025) / .005, 0., 1.)
    target[:, 0] = np.where(btc_eff < .30, -.75 * direction * scale, base[:, 0])
    target[eth_eff < cutoff, 1] = 0.
    return target


def plans(daily, stamps):
    dates = stamps[(stamps.weekday == 0) & (stamps.hour == 0)]
    names, signals, _ = candidates(daily, dates)
    base = 3*(.75*signals[0] + .25*signals[names.index('breakout_3d_every_7d')])
    past = np.log(daily.shift(1))
    eff = efficiency(past, 21).loc[dates]
    btc = eff.iloc[:, 0].to_numpy()
    eth = efficiency(past, 7).loc[dates].iloc[:, 1].to_numpy()
    vol = past.iloc[:, 0].diff().rolling(56).std().loc[dates].to_numpy()
    trend = np.mean([np.sign(past.iloc[:, 0].diff(w).loc[dates].to_numpy())
                     for w in (49, 56, 63)], axis=0)
    if not np.isfinite([btc, eth, vol, trend]).all():
        raise ValueError('Missing prior history')
    previous = base.copy()
    previous[btc < .30, 0] = 0.
    rules = {'previous': (previous, (.10, .12, 1.))}
    for center, cutoff, take in product((.0225, .025, .0275), (.05, .10, .15), (.11, .12, .13)):
        positions = exposure(base, btc, eth, vol, trend, center, cutoff)
        label = f'vol{center}_eth{cutoff}_take{take}'
        rules[label] = (positions, (.075, take, 1.))
    targets = np.zeros((len(rules), len(stamps), 2))
    targets[:, stamps.get_indexer(dates)] = np.stack([x for x, _ in rules.values()])
    if np.abs(targets).max() > .75:
        raise ValueError('Per-asset limit exceeded')
    return list(rules), targets, np.array([c for _, c in rules.values()]), eff


CANDIDATE = 'vol0.025_eth0.1_take0.11'


def summarize(rows):
    net = rows[:, 0]
    return dict(**stats(rows), net_sum=float(net.sum()), negative_sum=float(net[net<0].sum()),
                compounded_pct=float((np.prod(1+net/1000)-1)*100))


def rolling_choice(stressed, lookback=24):
    return np.array([np.argmax(rank(stressed[i-lookback:i]))
                     for i in range(lookback, len(stressed))])


def evaluate(daily, prices, rates):
    if list(prices.columns) != ['BTCUSDT', 'ETHUSDT'] or not rates.columns.equals(prices.columns):
        raise ValueError('Expected BTCUSDT, ETHUSDT in order')
    if not prices.index.equals(rates.index) or not np.isfinite(rates.values).all():
        raise ValueError('Invalid funding alignment')
    bounds = pd.date_range('2021-01-01', '2026-12-01', freq='MS', tz='UTC')
    if not prices.index.equals(pd.date_range(bounds[0], bounds[-1], freq='8h')):
        raise ValueError('Incomplete eight-hour prices')
    labels, targets, caps, eff = plans(daily, prices.index)
    chosen = labels.index(CANDIDATE)
    periods = list(zip(bounds, bounds[1:]))

    def replay(stress):
        return np.stack([month(prices, rates, targets, np.full(len(labels), 7), start, end,
                               stress=stress, caps=caps) for start, end in periods])

    normal, stressed = replay(1), replay(2)
    recent = np.arange(36, len(normal))
    rolling = rolling_choice(stressed[12:])
    fixed = int(rank(stressed[12:36]).argmax())
    report = dict(candidate=CANDIDATE, selected_on_2022_23=labels[fixed],
                  note='Retrospective family. Monthly resets at 1000 USDT. Drawdown sampled every 8h within each month.',
                  months=[], periods={})
    cols = {'previous': 0, 'candidate': chosen, 'fixed': fixed}
    for year in range(2021, 2027):
        idx = np.flatnonzero(bounds[:-1].year == year)
        report['periods'][str(year)] = {k: summarize(rows[idx, j])
            for name, j in cols.items() for k, rows in [(name, normal), (name+'_double', stressed)]}
    report['periods']['recent'] = {k: summarize(rows[recent, j])
        for name, j in dict(cols, rolling=rolling).items()
        for k, rows in [(name, normal), (name+'_double', stressed)]}
    report['neighbors'] = {name: summarize(normal[recent, j]) for j, name in enumerate(labels)}
    for i, (start, end) in enumerate(periods):
        record = {'month': start.strftime('%Y-%m')}
        if i >= 36:
            record.update(rolling=labels[rolling[i-36]], rolling_net=float(normal[i, rolling[i-36], 0]))
        for label in ('previous', 'candidate'):
            j = cols[label]
            journal = audit_month(prices, rates, targets[j], start, end, eff, *caps[j,:2])
            attribution = np.sum([row['net'] for row in journal], axis=0)
            net, dd, fees = normal[i, j]
            np.testing.assert_allclose(attribution.sum(), net, atol=1e-8, rtol=0)
            np.testing.assert_allclose(np.sum([row['cost'] for row in journal]), fees, atol=1e-8)
            record[label] = dict(net=float(net), dd=float(dd), fees=float(fees),
                                 by_coin=attribution.tolist(), journal=journal,
                                 double_net=float(stressed[i,j,0]))
        report['months'].append(record)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('december', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    report = evaluate(*inputs(args.folder, args.december))
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf-8')
    table = pd.DataFrame([{'month': rec['month'], **{
        f'{tag}_{key}': rec[tag][key] for tag in ('previous','candidate')
        for key in ('net','dd','fees','double_net')},
        'btc_net': rec['candidate']['by_coin'][0], 'eth_net': rec['candidate']['by_coin'][1],
        'rolling_net': rec.get('rolling_net')} for rec in report['months']])
    table.to_csv(args.output.with_suffix('.csv'), index=False, float_format='%.6f')
    for period, group in report['periods'].items():
        for key in (group if period == 'recent' else ('previous','candidate','candidate_double')):
            row = group[key]
            print(period, key, *(round(row[m], 2) for m in (
                'net_sum','compounded_pct','losses','in_band','worst_drawdown_pct','worst','negative_sum')))


if __name__ == '__main__':
    main()

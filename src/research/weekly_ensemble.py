"""Retrospective weekly BTC and ETH ensemble with a per-asset volatility cap."""
import argparse
import json
from pathlib import Path

import numpy as np

from .daily_trend import SIDE_COST, load_history
from .trend_audit import account, settlement_data
from .weekly_momentum import weekly_targets

GROUPS = ((21, 31, 41), (22, 29, 35))


def ensemble_targets(opens, groups=GROUPS, volatility_limit=.035):
    past = opens.shift(1)
    volatility = np.log(past).diff().rolling(56).std()
    votes = [np.sign(sum(np.sign(past.diff(days)) for days in group)) for group in groups]
    target = .25 * sum(votes) / len(votes)
    return target.mask(volatility >= volatility_limit, 0).where(volatility.notna())


def compare(folder):
    daily, _ = load_history(folder, '2026-11')
    prices, rates = settlement_data(folder, '2021-01')
    midnight = prices[prices.index.hour == 0]
    np.testing.assert_allclose(midnight, daily.loc[midnight.index], rtol=0, atol=1e-8)
    baseline = weekly_targets(daily)
    ensemble = ensemble_targets(daily)
    recent = ('2024-01-01', '2026-11-30')
    bear = ('2022-01-01', '2023-01-01')
    full = ('2021-01-01', '2026-11-30')

    def measure(signal, period, stress=1, journal=False, weekday=0):
        stats = account(prices, rates, signal, *period, stress, weekday=weekday)
        if not journal:
            stats.pop('journal')
        return stats

    periods = [full, recent, ('2021-01-01', '2024-01-01')]
    periods.extend((f'{year}-01-01', f'{year+1}-01-01') for year in range(2021, 2026))
    periods.append(('2026-01-01', '2026-11-30'))
    results = {}
    for period in periods:
        results['/'.join(period)] = {
            'previous': measure(baseline, period),
            'ensemble': measure(ensemble, period, journal=period == full),
            'previous_double_cost': measure(baseline, period, 2),
            'ensemble_double_cost': measure(ensemble, period, 2),
        }

    variants = {'remove_35': ensemble_targets(daily, (GROUPS[0], (22, 29)))}
    for offset in (-2, -1, 1, 2):
        shifted = tuple(tuple(d + offset for d in group) for group in GROUPS)
        variants[f'all_shift_{offset}'] = ensemble_targets(daily, shifted)
        variants[f'replace_35_with_{35+offset}'] = ensemble_targets(daily, (GROUPS[0], (22, 29, 35+offset)))
    for limit in (.03, .04):
        variants[f'vol_limit_{limit}'] = ensemble_targets(daily, volatility_limit=limit)
    tests = {}
    for period in (bear, recent, full):
        checks = {name: measure(signal, period) for name, signal in variants.items()}
        checks['tuesday'] = measure(ensemble, period, weekday=1)
        tests['/'.join(period)] = checks
    return dict(initial_usdt=1000, symbols=list(daily.columns), fee_per_side=SIDE_COST,
                groups=GROUPS, volatility_days=56, volatility_limit=.035, periods=results,
                sensitivity=tests, method='Monday 00:00 UTC. Average two majority signs per asset. Zero above or at 3.5% daily volatility. No future opens. Each asset capped at 25% notional at rebalance. Final exit at end timestamp.',
                limitations='Retrospective selection among thousands of parameter combinations, including 2022 and 2024-26. No independent holdout. 8h opens approximate funding marks and equity. No intrabar liquidation simulation.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.write_text(json.dumps(compare(args.folder), indent=2, allow_nan=False), encoding='utf-8')

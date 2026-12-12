"""BTC/ETH weekly return-sign challenger with fixed exposure and settlement costs."""
import argparse
import json
from pathlib import Path

import numpy as np

from .daily_trend import SIDE_COST, load_history, targets
from .trend_audit import account, settlement_data


def weekly_targets(opens, days=35):
    """Use only the last available prior UTC open and its lagged counterpart."""
    return .25 * np.sign(opens.shift(1).diff(days))


def compare(folder):
    daily, _ = load_history(folder, '2026-11')
    prices, rates = settlement_data(folder, '2021-01')
    midnight = prices[prices.index.hour == 0]
    np.testing.assert_allclose(midnight, daily.loc[midnight.index], rtol=0, atol=1e-8)
    baseline = targets(daily, 50, True)
    proposed = weekly_targets(daily)
    blend = (baseline + proposed) / 2
    development = ('2024-01-01', '2026-11-30')
    earlier = ('2021-01-01', '2024-01-01')

    def measure(signal, period, stress=1, weekday=0, journal=False):
        result = account(prices, rates, signal, *period, stress, weekday=weekday)
        if not journal:
            result.pop('journal')
        return result

    intervals = [earlier, development, ('2021-01-01', '2026-11-30')]
    intervals.extend((f'{year}-01-01', f'{year+1}-01-01') for year in range(2021, 2026))
    intervals.append(('2026-01-01', '2026-11-30'))
    periods = {}
    for period in intervals:
        periods['/'.join(period)] = {
            'baseline': measure(baseline, period),
            'challenger': measure(proposed, period, journal=period == development),
            'baseline_double_cost': measure(baseline, period, 2),
            'challenger_double_cost': measure(proposed, period, 2),
            'blend': measure(blend, period),
            'blend_double_cost': measure(blend, period, 2),
        }
    sensitivity = {}
    for period in (development, earlier):
        sensitivity['/'.join(period)] = {
            'lookback_days': {days: measure(weekly_targets(daily, days), period)
                              for days in (28, 33, 34, 35, 36, 37, 42)},
            'weekday_monday_zero': {day: measure(proposed, period, weekday=day)
                                    for day in range(7)},
        }
    return dict(periods=periods, sensitivity=sensitivity, initial_usdt=1000,
                execution_cost_per_side=SIDE_COST, symbols=list(daily.columns),
                method='25% signed notional per asset each Monday 00 UTC. Direction from previous daily open vs 35 days earlier. 8h open prices proxy funding marks. Close at end timestamp.',
                limitations='Selected from 126 configurations on 2024-01-01 to 2026-11-30. Earlier period previously used for baseline selection. No prospective evidence. Drawdown sampled every 8h.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.write_text(json.dumps(compare(args.folder), indent=2, allow_nan=False), encoding='utf-8')

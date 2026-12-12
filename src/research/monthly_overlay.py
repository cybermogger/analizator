"""Portfolio-level loss, profit and drawdown triggers for the two original sleeves."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .monthly_portfolio import candidates, inputs, month
from .monthly_stability import stats


def paths(daily, prices, rates, bounds, stress):
    names, signals, _ = candidates(daily, prices.index)
    primary = signals[0]
    breakout = signals[names.index('breakout_3d_every_7d')]
    options = []
    configs = []
    for share in (.5, .75, 1.):
        target = share * primary + (1-share) * breakout
        for size in (2, 2.5, 3, 3.5, 4):
            for loss in (.05, .08, .10):
                for take in (.12, .15, .18):
                    for trail in (.03, .06, 1.):
                        options.append(target * size)
                        configs.append((share, size, loss, take, trail))
    values = np.stack(options)
    weekly = np.full(len(options), 7)
    limits = np.array(configs)[:, 2:]
    results = [month(prices, rates, values, weekly, start, end, stress=stress, caps=limits)
               for start, end in zip(bounds, bounds[1:])]
    return configs, np.stack(results)


def select(history):
    net, dd = history[:, :, 0], history[:, :, 1]
    # Prefer broad progress over a single month. Treat small nearby parameter
    # changes as a neighborhood by averaging over the three exit settings.
    scores = (np.clip(net, -200, 150) + 60*(net >= 100) - 60*(net < 0)).mean(axis=0)
    scores -= dd.max(axis=0)
    grouped = scores.reshape(-1, 3, 3, 3)
    robust = .5*grouped + .5*grouped.mean(axis=(1, 2, 3), keepdims=True)
    return int(np.argmax(robust))


def study(daily, prices, rates):
    bounds = pd.date_range('2021-01-01', '2026-12-01', freq='MS', tz='UTC')
    configs, stressed = paths(daily, prices, rates, bounds, 2)
    _, base = paths(daily, prices, rates, bounds, 1)
    frozen = select(stressed[:36])
    recent = select(stressed[:60])
    adaptive = [select(stressed[i-24:i]) for i in range(36, len(base))]
    selected = base[np.arange(36, len(base)), adaptive]
    recent_fixed = base[60:, recent]
    diagnostic = select(stressed)
    same_size = configs.index((configs[frozen][0], 3, *configs[frozen][2:]))
    def breakdown(i):
        return dict(parameters=configs[i], all=stats(base[:,i]), after_2023=stats(base[36:,i]),
                    stress_after_2023=stats(stressed[36:,i]), year_2026=stats(base[60:,i]))
    return dict(count=len(configs), calibration_2021_23=breakdown(frozen),
                same_size_3x=breakdown(same_size),
                calibration_2021_25=breakdown(recent), rolling_after_2023=stats(selected),
                retrospective=breakdown(diagnostic),
                best_target_count=int((base[36:,:,0]>=100).sum(axis=0).max()),
                best_band_count=int(((base[36:,:,0]>=100)&(base[36:,:,0]<=200)).sum(axis=0).max()),
                fields=['ensemble share','size','loss','take','trail after 5%'],
                method='BTC/ETH, independent calendar months starting at 1000 USDT. Net weekly signals before trading. Check triggers every 8h and close on the next observation. Previous studies used all periods.',
                months=[dict(date=str(day.date())[:7], frozen_net=base[i,frozen,0],
                             frozen_dd=base[i,frozen,1], same_size_net=base[i,same_size,0],
                             same_size_dd=base[i,same_size,1], rolling_net=selected[i-36,0],
                             rolling_dd=selected[i-36,1], rolling_config=configs[adaptive[i-36]],
                             recent_net=recent_fixed[i-60,0] if i>=60 else None)
                        for i,day in enumerate(bounds[36:-1],36)])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('folder', 'december', 'output'):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    report = study(*inputs(args.folder, args.december))
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False))

"""Independent calendar-month BTC/ETH trials with rolling selection."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .daily_trend import SIDE_COST, load_history
from .trend_audit import settlement_data
from .weekly_ensemble import ensemble_targets


def inputs(folder, december):
    daily, _ = load_history(folder, '2026-11')
    prices, rates = settlement_data(folder, '2021-01')
    end = pd.Timestamp('2026-12-01', tz='UTC')
    for symbol in prices:
        bars = json.loads((december / f'{symbol}-klines-dec.json').read_text())
        fees = json.loads((december / f'{symbol}-fundingRate-dec.json').read_text())
        if bars[0][0] != end.value // 1_000_000 or fees[0]['symbol'] != symbol:
            raise ValueError('December boundary mismatch')
        if abs(fees[0]['fundingTime'] - bars[0][0]) > 60_000:
            raise ValueError('Missing funding at final close')
        prices.loc[end, symbol] = float(bars[0][1])
        rates.loc[end, symbol] = float(fees[0]['fundingRate'])
    midnight = prices.iloc[:-1:3]
    np.testing.assert_allclose(midnight, daily.loc[midnight.index], rtol=0, atol=1e-8)
    return daily, prices, rates


def candidates(daily, stamps):
    past = daily.shift(1)
    volatility = np.log(past).diff().rolling(28).std()
    rules = {'previous': (ensemble_targets(daily), 7)}
    for days in (3, 7, 14, 21, 28, 42, 63):
        direction = np.sign(past.diff(days))
        trend = np.sign(past - past.rolling(days).mean())
        high = past.shift().rolling(days).max()
        low = past.shift().rolling(days).min()
        breakout = (past > high).astype(float) - (past < low).astype(float)
        breakout = breakout.replace(0, np.nan).ffill().fillna(0.)
        for label, signal in [('momentum', direction), ('reversal', -direction),
                              ('average', trend), ('breakout', breakout)]:
            for cadence in (1, 3, 7):
                for cap in (False, True):
                    target = signal.mask(volatility >= .04, 0.) if cap else signal
                    key = f'{label}_{days}d_every_{cadence}d' + ('_vol' if cap else '')
                    rules[key] = (target * .25, cadence)
    values = np.stack([signal.reindex(stamps, method='ffill').values for signal, _ in rules.values()])
    if not np.isfinite(values).all():
        raise ValueError('Incomplete signals')
    return list(rules), values, np.array([step for _, step in rules.values()])


def month(prices, rates, signals, cadence, start, end, size=1, stress=1, caps=None, curve=None):
    """Value all portfolios every 8h. Initial positions wait for a scheduled decision."""
    equity = np.full(len(cadence), 1000.)
    peak = equity.copy()
    drawdown = np.zeros_like(equity)
    fees = np.zeros_like(equity)
    units = np.zeros((len(cadence), prices.shape[1]))
    paused = np.zeros(len(cadence), dtype=bool)
    left, right = prices.index.get_loc(start), prices.index.get_loc(end)
    bars, funding = prices.to_numpy(), rates.to_numpy()
    for i in range(left, right+1):
        current = bars[i]
        if i > left:
            equity += units @ (current - bars[i-1] - funding[i]*current)
        if (equity <= 0).any():
            raise ValueError('Portfolio depleted')
        stamp = prices.index[i]
        if stamp.hour == 0 or paused.any():
            if i == right:
                desired = np.zeros_like(units)
            elif stamp.hour == 0:
                scheduled = np.where(cadence == 7, stamp.weekday() == 0,
                                     (i-left)//3 % cadence == 0)
                desired = np.where(scheduled[:, None], signals[:, i] * size * equity[:, None] / current, units)
            else:
                desired = units.copy()
            desired[paused] = 0
            cost = np.abs(desired-units) @ current * SIDE_COST * stress
            equity -= cost
            fees += cost
            units = desired
        peak = np.maximum(peak, equity)
        drawdown = np.maximum(drawdown, 1-equity/peak)
        if curve is not None:
            curve.append(float(equity.item()))
        if caps is not None:
            # Trigger now, exit at the following 8h open. Stay flat until next month.
            loss, take, trail = caps.T
            paused |= (equity <= 1000*(1-loss)) | (equity >= 1000*(1+take))
            paused |= (peak >= 1050) & (equity <= peak*(1-trail))
    return np.column_stack((equity-1000, drawdown*100, fees))


def pick(history):
    # Rank by the typical net month under doubled execution costs, using past data only.
    pnl = history[:, :, 0]
    eligible = (history[:, :, 1].max(axis=0) <= 20) & (pnl.mean(axis=0) > 0)
    if not eligible.any():
        return 0
    return int(np.argmax(np.where(eligible, np.median(pnl, axis=0), -np.inf)))


def summary(rows):
    net, dd, fees = rows.T
    return dict(mean=float(net.mean()), median=float(np.median(net)), positive=int((net>0).sum()),
                months=len(net), worst=float(net.min()), best=float(net.max()),
                worst_drawdown_pct=float(dd.max()), mean_cost=float(fees.mean()))


def run(folder, december):
    daily, prices, rates = inputs(folder, december)
    names, signals, cadence = candidates(daily, prices.index)
    bounds = pd.date_range(prices.index[0], prices.index[-1], freq='MS')
    periods = list(zip(bounds[:-1], bounds[1:]))
    def replay(size, stress):
        return np.stack([month(prices, rates, signals, cadence, start, end, size, stress)
                         for start, end in periods])
    normal, stressed = replay(1, 1), replay(1, 2)
    larger = replay(2, 1)
    aggressive = replay(3, 1)
    split = 36
    fixed = pick(stressed[:split])
    rolling = [pick(stressed[i-24:i]) for i in range(split, len(periods))]
    retrospective = pick(stressed)
    indices = np.arange(split, len(periods))
    runs = {'previous': normal[indices, 0], 'fixed': normal[indices, fixed],
            'rolling': normal[indices, rolling], 'fixed_double_cost': stressed[indices, fixed],
            'fixed_double_size': larger[indices, fixed], 'previous_double_size': larger[indices, 0],
            'retrospective': normal[indices, retrospective]}
    limits = np.array([(loss, take, trail) for loss in (.03, .05, .08, 1.)
                       for take in (.05, .08, .12, 1.) for trail in (.02, .04, 1.)])
    expanded = np.broadcast_to(signals[:1], (len(limits), *signals.shape[1:]))
    weekly = np.full(len(limits), 7)
    def capped(size, stress):
        return np.stack([month(prices, rates, expanded, weekly, start, end, size, stress, limits)
                         for start, end in periods])
    capped_stress = capped(1, 2)
    best = pick(capped_stress[:split])
    capped_normal = capped(1, 1)
    runs['capped'] = capped_normal[indices, best]
    runs['capped_double_size'] = capped(2, 1)[indices, best]
    runs['capped_double_cost'] = capped_stress[indices, best]
    runs['previous_double_cost'] = stressed[indices, 0]
    runs['previous_half_size'] = replay(.5, 1)[indices, 0]
    runs['previous_3x'] = aggressive[indices, 0]
    # A slow confirmation for the previous model's flat weeks.
    past = daily.shift(1)
    direction = np.sign(past.diff(28))
    confirmed = direction.where(direction == np.sign(past - past.rolling(42).mean()), 0)
    fallback = .25 * confirmed * (.035 / np.log(past).diff().rolling(28).std()).clip(upper=1)
    primary = ensemble_targets(daily)
    combined = primary.where(primary != 0, fallback)
    overlay = combined.reindex(prices.index, method='ffill').to_numpy()[None, :, :]
    def hybrid(size, stress):
        return np.stack([month(prices, rates, overlay, np.array([7]), start, stop, size, stress)[0]
                         for start, stop in periods])
    combined_rows = hybrid(1, 1)
    combined_large = hybrid(2, 1)
    combined_high = hybrid(3, 1)
    runs['hybrid'] = combined_rows[indices]
    runs['hybrid_double_size'] = combined_large[indices]
    runs['hybrid_3x'] = combined_high[indices]
    runs['hybrid_double_cost'] = hybrid(1, 2)[indices]
    # Independent equal-capital sleeves. Each pays its own round-trip costs.
    # For drawdown, value the combined equity at each settlement, not individual maxima.
    half_stress = (stressed + stressed[:, :1]) / 2
    mixed_index = pick(half_stress)
    mixed_early = pick(half_stress[:split])
    def split_month(start, stop, rule, scale):
        curves = []
        results = []
        for i in (0, rule):
            curve = []
            stats = month(prices, rates, signals[i:i+1], cadence[i:i+1], start, stop,
                          size=scale, curve=curve)
            curves.append(curve)
            results.append(stats[0])
        values = np.r_[1000., np.mean(curves, axis=0)]
        row = np.mean(results, axis=0)
        row[1] = 100 * np.max(1 - values/np.maximum.accumulate(values))
        return row
    mix = np.stack([split_month(a, b, mixed_index, 1) for a,b in periods])
    mix2 = np.stack([split_month(a, b, mixed_index, 2) for a,b in periods])
    mix3 = np.stack([split_month(a, b, mixed_index, 3) for a,b in periods])
    runs['mixed_early'] = np.stack([split_month(a, b, mixed_early, 1) for a,b in periods[split:]])
    runs['mixed'], runs['mixed_2x'], runs['mixed_3x'] = mix[indices], mix2[indices], mix3[indices]
    return dict(initial=1000, symbols=list(prices.columns), count=len(names), per_side=SIDE_COST,
                caps_tested=len(limits), loss_take_trail=limits[best].tolist(),
                mixed_rule=names[mixed_index], mixed_early_rule=names[mixed_early],
                full_history={'previous':summary(normal[:,0]),'capped':summary(capped_normal[:,best]),
                              'previous_double_size':summary(larger[:,0]),'previous_3x':summary(aggressive[:,0]),
                              'hybrid':summary(combined_rows),'hybrid_double_size':summary(combined_large),
                              'hybrid_3x':summary(combined_high), 'mixed':summary(mix),
                              'mixed_2x':summary(mix2), 'mixed_3x':summary(mix3)},
                full_months=[dict(month=str(start.date())[:7], previous=normal[i,0,0],
                                  hybrid=combined_rows[i,0], hybrid_2x=combined_large[i,0],
                                  hybrid_3x=combined_high[i,0], previous_3x=aggressive[i,0,0],
                                  mixed=mix[i,0], mixed_2x=mix2[i,0], mixed_3x=mix3[i,0])
                             for i,(start, _) in enumerate(periods)],
                fixed_rule=names[fixed], retrospective_rule=names[retrospective],
                selection='Max median under double costs, mean > 0, worst intramonth 8h drawdown <= 20%. Fixed: Jan 2021-Dec 2023. Rolling: previous 24 months. Retrospective: all months.',
                caveats='Each month starts flat. Monday decisions for weekly rules, others from month start. Forced close at next midnight UTC month boundary. 8h funding using futures open proxy. No intrabar liquidation or depth. Dates previously researched.',
                comparison={key: summary(rows) for key, rows in runs.items()},
                all_months={name:summary(normal[:,i]) for i,name in enumerate(names)},
                months=[dict(month=str(bounds[i].date())[:7], rolling_rule=names[rolling[j]],
                             **{key:dict(net=row[j,0], max_dd_pct=row[j,1], cost=row[j,2]) for key,row in runs.items()})
                        for j,i in enumerate(indices)])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ('folder', 'december', 'output'):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    args.output.write_text(json.dumps(run(args.folder, args.december), indent=2, allow_nan=False))

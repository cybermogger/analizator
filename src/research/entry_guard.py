"""Causal weekly exposure filters, with calendar-month walk-forward evaluation."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .daily_trend import SIDE_COST
from .monthly_portfolio import candidates, inputs, month
from .monthly_stability import stats


def build_features(daily, rates, dates, positions):
    past = daily.shift(1)
    log_price = np.log(past)
    returns = log_price.diff()
    vol = returns.rolling(28).std()
    side = np.sign(positions)
    result = {'size': abs(positions), 'direction': side, 'vol': vol,
              'vol_ratio': returns.rolling(7).std() / vol,
              'funding': rates.rolling(21).sum().shift().reindex(daily.index) * side}
    for window in (3, 7, 14, 21, 28, 42, 56):
        change = log_price.diff(window)
        result[f'trend_{window}'] = side * change / (vol * np.sqrt(window))
        result[f'efficiency_{window}'] = abs(change) / returns.abs().rolling(window).sum()
    result['agreement'] = side * side.iloc[:, ::-1].to_numpy()
    result['shock'] = returns.abs().rolling(7).max() / vol
    result['correlation'] = vol*0 + returns.iloc[:, 0].rolling(21).corr(returns.iloc[:, 1]).to_numpy()[:, None]
    return {key: frame.loc[dates].to_numpy() for key, frame in result.items()}


def walk_forward(features, prices, funding, positions, dates, bounds):
    matrix = np.stack(list(features.values()), axis=2)
    index = prices.index.get_indexer(dates)
    bars = prices.to_numpy()
    paid = (prices * funding).cumsum().to_numpy()
    probability = np.full(positions.shape, .5)
    if not np.isfinite(matrix).all():
        raise ValueError('Missing pre-entry features')
    for start, end in zip(bounds, bounds[1:]):
        # Train on complete seven-day holding periods ending strictly before this month.
        eligible = index[index + 21 < prices.index.get_loc(start)]
        if len(eligible) < 52:
            continue
        outcome = (bars[eligible+21] - bars[eligible] - paid[eligible+21] + paid[eligible]) / bars[eligible]
        net = np.sign(positions[:len(eligible)]) * outcome - 2*SIDE_COST
        model = make_pipeline(StandardScaler(), LogisticRegression(C=.05, max_iter=500))
        model.fit(matrix[:len(eligible)].reshape(-1, matrix.shape[-1]), (net > 0).ravel())
        predict = (dates >= start) & (dates < end)
        probability[predict] = model.predict_proba(matrix[predict].reshape(-1, matrix.shape[-1]))[:,1].reshape(-1,2)
    return probability


def guard_masks(features, probability):
    masks = {'base': np.ones_like(probability)}
    for threshold in (.4, .45, .5, .55):
        masks[f'logistic_{threshold}'] = probability >= threshold
    for window in (7, 14, 28):
        for threshold in (.1, .2, .3):
            masks[f'efficiency_{window}_{threshold}'] = features[f'efficiency_{window}'] >= threshold
        for threshold in (-1, 0, 1):
            masks[f'trend_{window}_{threshold}'] = features[f'trend_{window}'] >= threshold
    for threshold in (1., 1.25, 1.5):
        masks[f'vol_ratio_{threshold}'] = features['vol_ratio'] <= threshold
    for threshold in (1.5, 2., 2.5):
        masks[f'shock_{threshold}'] = features['shock'] <= threshold
    masks['aligned'] = features['agreement'] > 0
    masks['no_weak'] = features['size'] >= .375
    for window in (14, 21, 28, 42, 56):
        for cutoff in (.10, .15, .20, .25, .30):
            for fraction in (0., .25, .50, .75):
                masks[f'partial_{window}_{cutoff}_{fraction}'] = np.where(
                    features[f'efficiency_{window}'] < cutoff, fraction, 1.)
    for window in (14, 21, 28):
        for cutoff in (.15, .20, .25, .30):
            flat = features[f'efficiency_{window}'] < cutoff
            for fraction in (0., .5):
                masks[f'btc_only_{window}_{cutoff}_{fraction}'] = np.column_stack(
                    (np.where(flat[:,0], fraction, 1.), np.ones(len(flat))))
            for label, warning in {
                'adverse': features['trend_7'] < 0,
                'jump': features['shock'] > 1.5,
                'crowded': features['funding'] > 0,
                'weak': features['size'] < .5,
                'conflict': features['agreement'] < 0,
                'both': flat[:, ::-1],
            }.items():
                for fraction in (0., .5):
                    masks[f'{label}_{window}_{cutoff}_{fraction}'] = np.where(flat & warning, fraction, 1.)
    return masks


def choose(history):
    net, dd = history[:,:,0], history[:,:,1]
    value = np.clip(net, -200, 150) + 60*(net >= 100) - 60*(net < 0)
    return int(np.argmax(value.mean(axis=0) - dd.max(axis=0)))


def audit_month(prices, funding, plan, start, end, efficiency, loss=.10, take=.12):
    """Reconcile the equity simulation to each coin and each holding interval."""
    equity = 1000.
    units = np.zeros(2)
    closed = False
    journal = []
    for stamp, row in prices.loc[start:end].iterrows():
        price = row.to_numpy()
        if journal:
            move = units * (price - previous)
            carry = -units * price * funding.loc[stamp].to_numpy()
            journal[-1]['price_pnl'] += move
            journal[-1]['funding'] += carry
            equity += float((move+carry).sum())
        previous = price
        if stamp == end or closed or (stamp.weekday() == 0 and stamp.hour == 0):
            desired = np.zeros(2) if stamp == end or closed else plan[prices.index.get_loc(stamp)]*equity/price
            fees = abs(desired-units)*price*SIDE_COST
            equity -= float(fees.sum())
            if stamp == end or closed:
                journal[-1]['cost'] += fees
                journal[-1]['exit'] = str(stamp)
                break
            journal.append(dict(entry=str(stamp), exposure=(desired*price).tolist(),
                                efficiency=efficiency.loc[stamp].tolist(),
                                price_pnl=np.zeros(2), funding=np.zeros(2), cost=fees))
            units = desired
        closed = equity <= 1000*(1-loss) or equity >= 1000*(1+take)
    for i, record in enumerate(journal):
        if i+1 < len(journal):
            record['exit'] = journal[i+1]['entry']
        record['net'] = (record['price_pnl']+record['funding']-record['cost']).tolist()
        for field in ('price_pnl', 'funding', 'cost'):
            record[field] = record[field].tolist()
    return journal


def research(daily, prices, funding):
    bounds = pd.date_range('2021-01-01', '2026-12-01', freq='MS', tz='UTC')
    trading_days = daily.index[daily.index >= bounds[0]]
    names, signals, _ = candidates(daily, trading_days)
    target = pd.DataFrame(3*(.75*signals[0]+.25*signals[names.index('breakout_3d_every_7d')]),
                          index=trading_days, columns=daily.columns)
    dates = prices.index[(prices.index.weekday == 0) & (prices.index.hour == 0)
                         & (prices.index >= prices.index[21])]
    positions = target.loc[dates].to_numpy()
    features = build_features(daily, funding, dates, target)
    probability = walk_forward(features, prices, funding, positions, dates, bounds)
    masks = guard_masks(features, probability)
    policies = list(masks)
    weekly = np.stack(list(masks.values())) * positions
    plans = np.zeros((len(policies), len(prices), 2))
    plans[:, prices.index.get_indexer(dates)] = weekly
    limits = np.tile([.10, .12, 1.], (len(plans), 1))
    def replay(stress):
        return np.stack([month(prices, funding, plans, np.full(len(plans),7), start, end,
                               stress=stress, caps=limits) for start,end in zip(bounds,bounds[1:])])
    normal, stressed = replay(1), replay(2)
    test = np.arange(36,len(normal))
    fixed = choose(stressed[12:36])
    rolling = [choose(stressed[i-24:i]) for i in test]
    summary = {name:stats(normal[test,j]) for j,name in enumerate(policies)}
    result = dict(fixed=policies[fixed], rolling=stats(normal[test,rolling]),
                  all_filters=summary, early_stats={name:stats(stressed[12:36,j]) for j,name in enumerate(policies)})
    chosen = policies.index('btc_only_21_0.3_0.0')
    efficiency = pd.DataFrame(features['efficiency_21'], index=dates, columns=prices.columns)
    result.update(symbols=list(prices.columns), starting_equity=1000, candidate=policies[chosen],
                  tested=len(policies), candidate_stress=stats(stressed[test,chosen]),
                  selection='Exploratory candidate chosen after reviewing 2024-2026. Fixed and rolling comparisons use earlier months only for filter ranking. Base signals were already researched on these years.',
                  execution='Prior daily opens only. Monday UTC. BTC target zero if absolute 21-day log return divided by sum of absolute daily log returns is below 0.30. ETH unchanged. 8h equity and funding proxy. Exit one observation after +12% or -10% trigger. Final close on next month boundary.',
                  months=[])
    for i in test:
        start, end = bounds[i], bounds[i+1]
        entry = dict(month=str(start.date())[:7], rolling_policy=policies[rolling[i-36]],
                     rolling_net=normal[i,rolling[i-36],0], fixed_net=normal[i,fixed,0],
                     double_cost_net=stressed[i,chosen,0])
        for key,j in [('base',0),('candidate',chosen)]:
            journal = audit_month(prices, funding, plans[j], start, end, efficiency)
            net = np.sum([row['net'] for row in journal],axis=0)
            np.testing.assert_allclose(net.sum(), normal[i,j,0], atol=1e-8)
            entry[key] = dict(net=normal[i,j,0], dd=normal[i,j,1], by_coin=net.tolist(),
                              fees=normal[i,j,2], journal=journal)
        result['months'].append(entry)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('folder', 'december', 'output'):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    report = research(*inputs(args.folder, args.december))
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False))

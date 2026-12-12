"""Offline comparison of slower portfolio signals on Binance USD-M futures."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.neural_network import MLPRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .signal_audit import SYMBOLS

MONTHS = tuple(f'2026-{month:02}' for month in range(7, 12))
FEE = 0.0008  # per side: 5 bps fee, 1 bp spread, 2 bps slippage
REBALANCE_EVERY = 3  # 4h bars
SWITCH_COST = 0.0008  # frozen before loading the Dec 11 holdout
STRICT_SWITCH_GRID_BPS = (12, 16, 24, 32, 48, 64, 96, 128)


def load_market(folder, end='2026-12-11', december='dec'):
    opens, closes, volumes, funding = {}, {}, {}, {}
    for symbol in SYMBOLS:
        candles = [pd.read_csv(folder / f'{symbol}-4h-{month}.zip', header=None)
                   for month in MONTHS]
        candles.append(pd.DataFrame(json.loads(
            (folder / f'{symbol}-klines-{december}.json').read_text())))
        bars = pd.concat(candles)
        bars = bars[pd.to_numeric(bars[0], errors='coerce').notna()].astype(float)
        bars.index = pd.to_datetime(bars[0].astype('int64'), unit='ms', utc=True)
        if bars.index.has_duplicates or not bars.index.is_monotonic_increasing:
            raise ValueError(f'Invalid candle timestamps for {symbol}')
        opens[symbol], closes[symbol], volumes[symbol] = bars[1], bars[4], bars[7]
        rates = [pd.read_csv(folder / f'{symbol}-fundingRate-{month}.zip')
                 .rename(columns={'calc_time': 'time', 'last_funding_rate': 'rate'})
                 [['time', 'rate']] for month in MONTHS]
        rates.append(pd.DataFrame(json.loads(
            (folder / f'{symbol}-fundingRate-{december}.json').read_text()))
            .rename(columns={'fundingTime': 'time', 'fundingRate': 'rate'})[['time', 'rate']])
        payments = pd.concat(rates).astype({'time': 'int64', 'rate': 'float64'})
        payments.index = pd.to_datetime(payments['time'], unit='ms', utc=True)
        if (payments.index.has_duplicates or not payments.index.is_monotonic_increasing
                or payments.index.to_series().diff().max() > pd.Timedelta('8h1min')
                or not np.isfinite(payments['rate']).all()
                or payments.index[0] > bars.index[0] + pd.Timedelta('8h')
                or payments.index[-1] < bars.index[-1] - pd.Timedelta('8h')):
            raise ValueError(f'Invalid funding history for {symbol}')
        # A payment on a rebalance boundary belongs to the position held into it.
        funding[symbol] = payments['rate'].groupby(funding_bucket(payments.index)).sum()
    index = pd.date_range('2026-07-01', end, freq='4h', tz='UTC')
    prices, settled, volume = (pd.DataFrame(items).reindex(index)
                               for items in (opens, closes, volumes))
    for field in (prices, settled, volume):
        if not np.isfinite(field).all().all() or (field <= 0).any().any():
            raise ValueError('Missing or invalid market history')
    return prices, settled, volume, pd.DataFrame(funding).reindex(index).fillna(0)


def funding_bucket(timestamps):
    # Exchange clock jitter of a few milliseconds must not shift settlement 4h.
    return (timestamps - pd.Timedelta('1s')).ceil('4h')


def features(closes, volumes, funding):
    # Delay price and volume by a full 4h bar after their close.
    close, volume = closes.shift(2), volumes.shift(2)
    returns = np.log(close).diff()
    values = {}
    for bars in (1, 6, 18, 42):
        momentum = np.log(close).diff(bars)
        values[f'momentum_{bars}'] = momentum
        values[f'relative_{bars}'] = momentum.sub(momentum.mean(axis=1), axis=0)
    values['volatility'] = returns.rolling(18).std()
    values['relative_volume'] = np.log(volume / volume.rolling(18).median())
    values['past_funding'] = funding.shift().rolling(18).sum()
    return values, np.stack(list(values.values()), axis=-1)


def fit_scores(matrix, prices):
    horizon = REBALANCE_EVERY
    target = np.log(prices.shift(-horizon) / prices)
    target = target.sub(target.mean(axis=1), axis=0).clip(-0.15, 0.15)
    cutoff = pd.Timestamp('2026-09-01', tz='UTC')
    training = (prices.index + pd.Timedelta(f'{4*horizon}h') < cutoff)
    training &= prices.index.hour.isin((0, 12))
    finite = np.isfinite(matrix).all(axis=-1)
    valid = training[:, None] & finite & np.isfinite(target.to_numpy())
    model = make_pipeline(StandardScaler(), MLPRegressor(
        hidden_layer_sizes=(16,), activation='tanh', solver='lbfgs',
        max_iter=3000, alpha=5, random_state=17))
    model.fit(matrix[valid], 100 * target.to_numpy()[valid])
    scores = np.full(finite.shape, np.nan)
    scores[finite] = model.predict(matrix[finite])
    return pd.DataFrame(scores, index=prices.index, columns=prices.columns)


def weights(scores, previous, buffered):
    order = np.argsort(scores, kind='stable')
    if not buffered:
        previous = np.zeros_like(previous)
    target = np.zeros_like(scores)
    for ranking, sign in ((order, -1), (order[::-1], 1)):
        retained = [i for i in ranking[:4] if previous[i] * sign > 0]
        additions = [i for i in ranking if i not in retained]
        target[(retained + additions)[:2]] = sign * 0.25
    return target


def covers_switch_cost(current_notionals, desired_notionals, scores, cost):
    change = desired_notionals - current_notionals
    # Scores are 100 times predicted market-relative log returns over 12h.
    expected_gain = float(change @ (scores / 100))
    execution_cost = float(np.abs(change).sum() * cost)
    return expected_gain > execution_cost


def simulate(prices, funding, scores, name, start, end, cost, *, switch_gate=False,
             switch_cost=SWITCH_COST):
    price = prices.loc[start:end].to_numpy()
    rates = funding.loc[start:end].to_numpy()
    ranks = scores.loc[start:end].to_numpy()
    equity, total_cost, funding_pnl, turnover = 1000., 0., 0., 0.
    units = np.zeros(price.shape[1])
    targets = units.copy()
    curve = [equity]
    candidates = skipped = 0
    skipped_rotations = skipped_orders = executed_orders = 0
    for i, current in enumerate(price):
        if i:
            equity += float(units @ (current - price[i-1]))
            payment = float(-(units * current) @ rates[i])
            equity += payment
            funding_pnl += payment
        candidate = targets.copy()
        if i == len(price)-1:
            candidate.fill(0)
        elif i % REBALANCE_EVERY != 0:
            curve.append(equity)
            continue
        elif name == 'btc':
            candidate[0] = 1.
        elif name != 'cash':
            candidate = weights(ranks[i], targets, name.endswith('_buffer'))
        desired = equity * candidate / current
        # A simulated order is one net notional adjustment per symbol.
        order_count = int(np.count_nonzero(np.abs(desired - units) * current > 1e-8))
        if 0 < i < len(price)-1 and np.any(units) and not np.allclose(desired, units):
            candidates += 1
            if switch_gate and not covers_switch_cost(units * current, desired * current,
                                                      ranks[i], switch_cost):
                skipped += 1
                skipped_orders += order_count
                skipped_rotations += int(np.any(np.sign(candidate) != np.sign(targets)))
                curve.append(equity)
                continue
        targets = candidate
        executed_orders += order_count
        traded = float(np.abs(desired - units) @ current)
        turnover += traded
        fee = traded * cost
        total_cost += fee
        equity -= fee
        units = desired
        curve.append(equity)
    values = np.asarray(curve)
    return dict(pnl=equity-1000, balance=equity, costs=total_cost, funding=funding_pnl,
                turnover=turnover, drawdown_percent=float((1-values/np.maximum.accumulate(values)).max()*100),
                rebalance_candidates=candidates, blocked_rebalances=skipped,
                blocked_rotations=skipped_rotations, blocked_orders=skipped_orders,
                executed_orders=executed_orders)


def compare_switch_gate(folder, end):
    prices, closes, volume, funding = load_market(folder, end=end, december='fresh')
    _, matrix = features(closes, volume, funding)
    scores = fit_scores(matrix, prices)
    periods = {'continuous_post_training': ('2026-09-01', end),
               'continuous_november_onward': ('2026-11-01', end),
               'fresh': ('2026-12-11', end),
               'retrospective_november': ('2026-11-01', '2026-12-01')}
    results = {}
    for label, (start, stop) in periods.items():
        bounds = tuple(pd.Timestamp(day, tz='UTC') for day in (start, stop))
        results[label] = {'start_utc': str(bounds[0]), 'end_utc': str(bounds[1])}
        for gate in (False, True):
            key = 'cost_filter' if gate else 'baseline'
            results[label][key] = simulate(prices, funding, scores, 'neural_buffer',
                                           *bounds, FEE, switch_gate=gate)
    return dict(start_capital_usdt=1000, switch_cost_per_side_bps=SWITCH_COST*10000,
                execution_cost_per_side_bps=FEE*10000, forecast_hours=12, periods=results)


def calibrate_strict_switch(folder):
    prices, closes, volume, funding = load_market(folder, end='2026-11-01')
    _, matrix = features(closes, volume, funding)
    scores = fit_scores(matrix, prices)
    periods = (('2026-09-01', '2026-10-01'), ('2026-10-01', '2026-11-01'))
    trials = []
    for bps in STRICT_SWITCH_GRID_BPS:
        months = {}
        for start, stop in periods:
            bounds = tuple(pd.Timestamp(day, tz='UTC') for day in (start, stop))
            months[start] = simulate(prices, funding, scores, 'neural_buffer', *bounds, FEE,
                                     switch_gate=True, switch_cost=bps / 10_000)
        trials.append(dict(threshold_bps=bps, months=months,
                           worst_pnl=min(month['pnl'] for month in months.values()),
                           blocked_rotations=sum(month['blocked_rotations'] for month in months.values())))
    eligible = [trial for trial in trials if trial['blocked_rotations'] > 0]
    if not eligible:
        raise ValueError('No candidate blocked a change in portfolio holdings during calibration')
    winner = max(eligible, key=lambda trial: (trial['worst_pnl'], -trial['threshold_bps']))
    return dict(threshold_bps=winner['threshold_bps'], executions_cost_bps=FEE*10_000,
                selection='At least one blocked rotation; maximize worst monthly PnL; ties use lower threshold',
                source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), trials=trials)


def replay_frozen_switch(folder, end, lock):
    if lock['source_sha256'] != hashlib.sha256(Path(__file__).read_bytes()).hexdigest():
        raise ValueError('Research code changed after calibration')
    bps = lock['threshold_bps']
    prices, closes, volume, funding = load_market(folder, end=end, december='fresh')
    _, matrix = features(closes, volume, funding)
    scores = fit_scores(matrix, prices)
    periods = {'post_calibration': ('2026-11-01', end), 'december': ('2026-12-01', end)}
    results = {}
    for label, days in periods.items():
        bounds = tuple(pd.Timestamp(day, tz='UTC') for day in days)
        results[label] = dict(start_utc=str(bounds[0]), end_utc=str(bounds[1]),
                              baseline=simulate(prices, funding, scores, 'neural_buffer', *bounds, FEE),
                              cost_filter=simulate(prices, funding, scores, 'neural_buffer', *bounds, FEE,
                                                   switch_gate=True, switch_cost=bps / 10_000))
    return dict(start_capital_usdt=1000, execution_cost_bps=FEE*10_000,
                forecast_hours=4*REBALANCE_EVERY, calibration=lock,
                evaluation_note='Periods excluded from threshold fitting, but previously used in other comparisons.',
                periods=results)


def load_spot(folder, index, symbols):
    series = {}
    for symbol in symbols:
        frames = [pd.read_csv(folder / f'spot-{symbol}-4h-{month}.zip', header=None)
                  for month in MONTHS]
        frames.append(pd.DataFrame(json.loads((folder / f'spot-{symbol}-dec.json').read_text())))
        bars = pd.concat(frames)
        timestamp = pd.to_numeric(bars[0], errors='raise').astype('int64')
        timestamp = timestamp.where(timestamp < 10**14, timestamp // 1000)
        series[symbol] = pd.Series(bars[1].astype(float).to_numpy(),
                                   index=pd.to_datetime(timestamp, unit='ms', utc=True))
    spot = pd.DataFrame(series).reindex(index)
    if not np.isfinite(spot).all().all() or (spot <= 0).any().any():
        raise ValueError('Missing or invalid spot history')
    return spot


def simulate_carry(spot, futures, funding, signal, multiplier):
    spot, futures, funding, signal = (frame.to_numpy() for frame in (spot, futures, funding, signal))
    sleeves = np.full(spot.shape[1], 1000. / spot.shape[1])
    units = np.zeros_like(sleeves)
    curve = [1000.]
    total_cost = funding_pnl = basis_pnl = 0.
    for i, current in enumerate(spot):
        if i:
            basis = units * ((current - spot[i-1]) - (futures[i] - futures[i-1]))
            payment = units * futures[i] * funding[i]
            sleeves += basis + payment
            basis_pnl += float(basis.sum())
            funding_pnl += float(payment.sum())
        if i == len(spot)-1 or i % 6 == 0:
            enter = (units == 0) & signal[i] & (sleeves > 0) & (i < len(spot)-1)
            leave = ~signal[i] | (i == len(spot)-1)
            desired = np.where(leave, 0., units)
            desired[enter] = 0.6 * sleeves[enter] / np.maximum(current[enter], futures[i, enter])
            # 10 bps spot fee plus 3 bps friction, 8 bps on the futures leg.
            cost = abs(desired - units) * multiplier * (0.0013 * current + FEE * futures[i])
            total_cost += float(cost.sum())
            sleeves -= cost
            units = desired
        curve.append(float(sleeves.sum()))
    values = np.asarray(curve)
    return dict(pnl=values[-1]-1000, balance=values[-1], costs=total_cost, funding=funding_pnl,
                basis_pnl=basis_pnl,
                drawdown_percent=float((1-values/np.maximum.accumulate(values)).max()*100))


def carry_results(folder, prices, funding, periods):
    symbols = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT']
    spot, futures, rates = load_spot(folder, prices.index, symbols), prices[symbols], funding[symbols]
    # 12 bps accumulated over the prior week as a fixed entry/exit threshold.
    filter_signal = rates.shift().rolling(42).sum() > 0.0012
    signals = {'constant': pd.DataFrame(True, index=spot.index, columns=symbols),
               'funding_filter': filter_signal}
    carry_periods = {**periods,
                     'september_october_continuous': (periods['september'][0], periods['october'][1]),
                     'november_december_continuous': (periods['november'][0], periods['december_1_10'][1])}
    return {period: {name: {label: simulate_carry(spot.loc[start:end], futures.loc[start:end],
                rates.loc[start:end], signal.loc[start:end], multiplier)
                for label, multiplier in [('base', 1), ('stress', 2)]}
            for name, signal in signals.items()} for period, (start, end) in carry_periods.items()}


def run(folder):
    prices, closes, volume, funding = load_market(folder)
    feature_map, matrix = features(closes, volume, funding)
    neural = fit_scores(matrix, prices)
    scores = {'cash': neural, 'btc': neural, 'momentum_24h': feature_map['momentum_6'],
              'momentum_72h': feature_map['momentum_18'],
              'momentum_72h_buffer': feature_map['momentum_18'],
              'neural': neural, 'neural_buffer': neural}
    periods = {'september': ('2026-09-01', '2026-10-01'),
               'october': ('2026-10-01', '2026-11-01'),
               'november': ('2026-11-01', '2026-12-01'),
               'december_1_10': ('2026-12-01', '2026-12-11')}
    periods = {k: tuple(pd.Timestamp(day, tz='UTC') for day in bounds)
               for k, bounds in periods.items()}

    def evaluate(period):
        results = {}
        for name, score in scores.items():
            start, end = periods[period]
            if not np.isfinite(score.loc[start:end]).all().all():
                raise ValueError(f'Missing scores for {name} in {period}')
            results[name] = {label: simulate(prices, funding, score, name, start, end, cost)
                             for label, cost in [('base', FEE), ('stress', 2*FEE)]}
        return results

    validation = {period: evaluate(period) for period in ('september', 'october')}
    eligible = [name for name in scores if name not in ('btc', 'cash')]
    def worst_validation(name):
        return min(month[name]['stress']['pnl'] for month in validation.values())
    challenger = max(eligible, key=worst_validation)
    selected = challenger if worst_validation(challenger) > 0 else 'cash'
    return dict(symbols=SYMBOLS, equity_usdt=1000, base_cost_per_side_bps=8,
                train_period='2026-07-01 / 2026-09-01 UTC',
                price_signal_lag_hours_after_close=4, rebalance_hours=12,
                challenger=challenger, selected=selected, validation=validation,
                checks={period: evaluate(period) for period in ('november', 'december_1_10')},
                carry=carry_results(folder, prices, funding, periods))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('report', type=Path)
    parser.add_argument('--switch-test-end', help='UTC 4h boundary for the frozen December comparison')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--calibrate-strict-switch', action='store_true')
    mode.add_argument('--frozen-switch', type=Path)
    args = parser.parse_args()
    if args.calibrate_strict_switch:
        result = calibrate_strict_switch(args.folder)
    elif args.frozen_switch:
        if not args.switch_test_end:
            parser.error('--frozen-switch requires --switch-test-end')
        lock = json.loads(args.frozen_switch.read_text(encoding='utf-8'))
        result = replay_frozen_switch(args.folder, args.switch_test_end, lock)
    else:
        result = (compare_switch_gate(args.folder, args.switch_test_end) if args.switch_test_end
                  else run(args.folder))
    args.report.write_text(json.dumps(result, indent=2, allow_nan=False), encoding='utf-8')

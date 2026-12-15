import json

import numpy as np
import pandas as pd
import pytest

from src.research.calendar_now import _position_changes, calculate
from src.research.daily_history import SYMBOLS
from src.research.daily_trend import SIDE_COST
from src.research.monthly_adaptive import signals
from src.research.monthly_calendar import (PORTFOLIOS, RULES, adaptive_rules, adaptive_signals,
                                           allocations, cautious_rules, portfolio)
from src.research.monthly_upside import replay


def market(end='2024-01-01'):
    stamps = pd.date_range('2022-10-01', end, tz='UTC', freq='8h')
    trend = np.outer(np.arange(len(stamps)) / 3., [.002, .001])
    prices = pd.DataFrame([100., 20.] * np.exp(trend), index=stamps, columns=SYMBOLS)
    daily = prices.iloc[::3].copy()
    prices = prices.loc['2023-02-01':].copy()
    return (daily, prices, prices * 0., prices.values[:-1] * 1.002, prices.values[:-1] * .998)


def assert_balanced(mark):
    rows = mark['positions']
    assert mark['realized_profit'] >= 0 >= mark['realized_loss']
    realized = mark['realized_profit'] + mark['realized_loss'] + mark['funding'] - mark['fees']
    assert mark['realized_net'] == pytest.approx(realized)
    assert mark['balance'] == pytest.approx(1000 + realized)
    assert mark['unrealized'] == pytest.approx(sum(p['unrealized'] for p in rows))
    assert mark['net'] == pytest.approx(realized + mark['unrealized'])
    assert mark['equity'] == pytest.approx(mark['balance'] + mark['unrealized'])
    assert mark['leverage'] == pytest.approx(mark['gross'] / mark['equity'])
    assert mark['leverage'] == pytest.approx(sum(p['exposure_x'] for p in rows))
    for row in rows:
        assert row['exposure_x'] == pytest.approx(abs(row['notional']) / mark['equity'])
        if row['units']:
            pnl = row['units'] * (row['price'] - row['entry_price'])
            assert row['unrealized'] == pytest.approx(pnl)
        else:
            assert row['entry_price'] is None and row['unrealized'] == 0.


def test_month_opens_on_monday_and_charges_only_entry_costs():
    marks = calculate(*market())
    json.dumps(marks, allow_nan=False)
    assert set(marks) == {'balanced', 'dual', 'cautious', 'adaptive'}
    for name, gross in [('balanced', 6870.), ('dual', 6720.), ('cautious', 1890.), ('adaptive', 2670.)]:
        mark = marks[name]
        assert_balanced(mark)
        assert mark['unrealized'] == mark['funding'] == 0.
        assert mark['realized_loss'] == mark['realized_profit'] == 0.
        assert mark['gross'] == pytest.approx(gross)
        assert mark['fees'] == pytest.approx(gross * SIDE_COST)
        assert mark['net'] == pytest.approx(-mark['fees'])
        assert mark['equity'] == pytest.approx(1000 + mark['net'])
        assert mark['drawdown_pct'] == pytest.approx(mark['fees'] / 10.)
        assert [p['symbol'] for p in mark['positions']] == list(SYMBOLS)
        for p in mark['positions']:
            assert p['notional'] == pytest.approx(gross / 2)
            assert p['units'] * p['price'] == pytest.approx(p['notional'])
        assert sum(b['share'] for b in mark['books']) == pytest.approx(1.)
        assert sum(b['equity'] for b in mark['books']) == pytest.approx(mark['equity'])
    assert [b['share'] for b in marks['balanced']['books']] == pytest.approx([.22, .27, .36, .15])
    assert [b['share'] for b in marks['cautious']['books']] == pytest.approx([.22, .27, .36, .15])
    assert [b['share'] for b in marks['adaptive']['books']] == pytest.approx([.22, .27, .36, .15])


def test_adaptive_sizing_uses_prior_covariance_and_keeps_base_unchanged():
    stamp = pd.DatetimeIndex(['2024-01-01'], tz='UTC')
    days = pd.date_range(end=stamp[0], periods=24, freq='D')
    moves = np.tile([.03, -.03], 12)
    daily = pd.DataFrame(np.exp(moves.cumsum())[:, None] * [100., 20.], index=days, columns=SYMBOLS)
    rules = adaptive_rules()
    assert rules['base'] == RULES['base']
    assert all(rule.gross <= 3. for rule in rules.values())
    targets = {rule.sizing: np.array([[.5, .5]]) for rule in rules.values()}
    targets['slow_vol'] = np.array([[.5, -.5]])  # perfectly hedged here
    inputs = {k: v.copy() for k, v in targets.items()}
    result = adaptive_signals(daily, stamp, targets)
    for key in ('normalized_vol', 'vol84_2'):
        allocation = 3. * result[key][0]
        previous = np.diff(np.log(daily.iloc[-23:-1].values), axis=0)
        assert np.std(previous @ allocation, ddof=1) == pytest.approx(.03)
        assert 0 < np.abs(allocation).sum() < 3.
    np.testing.assert_array_equal(result['original'], targets['original'])
    np.testing.assert_array_equal(result['slow_vol'], targets['slow_vol'])
    daily.iloc[-1] *= 10.  # The execution print is not available to the forecast.
    changed = adaptive_signals(daily, stamp, targets)
    for key, original in inputs.items():
        np.testing.assert_array_equal(original, targets[key])
        np.testing.assert_array_equal(changed[key], result[key])
    with pytest.raises(ValueError, match='covariance'):
        adaptive_signals(daily.iloc[-21:], stamp, targets)


def test_cautious_changes_sizing_only_at_rebalance():
    from dataclasses import replace
    for key, rule in cautious_rules().items():
        assert rule == replace(RULES[key], gross=min(2., RULES[key].gross))
    assert RULES['slow10'].gross == 10.
    daily, prices, rates, high, low = market('2024-01-01 08:00')
    prices.iloc[-1] *= .8
    low[-1] *= .8
    book = calculate(daily, prices, rates, high, low)['cautious']
    assert_balanced(book)
    assert len(book['signals']) == 2
    assert book['leverage'] > 2.  # No forced intrabar deleveraging.


def test_open_month_matches_calendar_trace_before_close_with_funding():
    daily, prices, rates, high, low = market('2024-02-01')
    rates.iloc[:, :] = .0002
    bounds = pd.date_range(prices.index[0], prices.index[-1], freq='MS')
    targets = signals(daily, prices.index)
    cutoff = pd.Timestamp('2024-01-22 08:00', tz='UTC')
    n = prices.index.get_loc(cutoff)
    step = n - prices.index.get_loc(bounds[-2])
    actual = calculate(daily.loc[:cutoff], prices.iloc[:n+1], rates.iloc[:n+1], high[:n], low[:n])
    for name, snapshot in actual.items():
        assert_balanced(snapshot)
        trace = []
        rules = {'cautious': cautious_rules(), 'adaptive': adaptive_rules()}.get(name, RULES)
        sizes = adaptive_signals(daily, prices.index, targets) if name == 'adaptive' else targets
        rows = replay(prices, rates, high, low, sizes, list(rules.values()), bounds, trace=trace)
        cash = allocations(rows[:, 0, 0], PORTFOLIOS['dual' if name == 'dual' else 'balanced'])
        _, curves, _ = portfolio(trace, rows, cash)
        curve = curves[-1, :step + 1]
        assert snapshot['equity'] == pytest.approx(curve[-1])
        peak = np.maximum.accumulate(np.maximum(1000., curve))
        assert snapshot['drawdown_pct'] == pytest.approx(100 * (1 - curve / peak).max())
        assert snapshot['gross'] > 0


def test_new_non_monday_month_resets_every_book_before_first_decision():
    for mark in calculate(*market('2024-02-02')).values():
        assert_balanced(mark)
        assert mark['signals'] == []
        assert mark['equity'] == pytest.approx(1000.)
        assert mark['gross'] == mark['fees'] == mark['drawdown_pct'] == 0.
        assert not any(b['paused'] for b in mark['books'])


def test_reserve_breach_removes_only_the_failed_accounts():
    daily, prices, rates, high, low = market('2024-01-01 08:00')
    low[-1, 0] *= .2
    for name, mark in calculate(daily, prices, rates, high, low).items():
        assert_balanced(mark)
        base, *rest = mark['books']
        assert base['rule'] == 'base' and not base['failed']
        if name == 'cautious':
            assert not any(b['failed'] for b in rest)
            assert all(event['action'] == 'open' for event in mark['signals'])
            continue
        assert all(b['failed'] and b['paused'] and b['equity'] == 0 for b in rest)
        assert 0 < mark['equity'] == pytest.approx(base['equity'])
        # Failed sleeves lose the remaining collateral, not a second set of costs.
        rules = adaptive_rules() if name == 'adaptive' else RULES
        wiped = sum(b['share'] * 1000 * (1 - rules[b['rule']].gross * SIDE_COST) for b in rest)
        assert mark['realized_loss'] == pytest.approx(-wiped)
        assert len(mark['signals']) == 4
        for event, pos in zip(mark['signals'][2:], mark['positions']):
            assert event['action'] == 'writeoff' and event['price'] is None
            assert event['after'] == pos['units'] and event['after'] > 0


def test_short_positions_receive_positive_funding_on_carried_units_only():
    daily, prices, rates, _, _ = market('2024-01-01 08:00')
    daily, prices = 10000. / daily, 10000. / prices
    rates.iloc[-1, :] = .0008
    high, low = prices.values[:-1] * 1.002, prices.values[:-1] * .998
    for mark in calculate(daily, prices, rates, high, low).values():
        assert_balanced(mark)
        units = np.array([p['units'] for p in mark['positions']])
        assert (units < 0).all()
        change = prices.values[-1] - prices.values[-2]
        funding = -(units @ prices.values[-1]) * .0008
        assert mark['funding'] == pytest.approx(funding)
        assert mark['unrealized'] == pytest.approx(units @ change)
        assert mark['net'] == pytest.approx(units @ change + funding - mark['fees'])


def test_full_liquidation_cannot_leave_live_exposure_or_undefined_json_numbers():
    daily, prices, rates, _, _ = market('2024-01-01 16:00')
    daily, prices = 10000. / daily, 10000. / prices
    high, low = prices.values[:-1] * 1.002, prices.values[:-1] * .998
    high[-2] *= 10
    for mark in calculate(daily, prices, rates, high, low).values():
        json.dumps(mark, allow_nan=False)
        assert mark['equity'] == mark['gross'] == mark['unrealized'] == 0.
        assert mark['balance'] == pytest.approx(0.)
        assert mark['realized_net'] == pytest.approx(-1000.)
        assert mark['realized_profit'] == 0.
        assert mark['realized_loss'] - mark['fees'] == pytest.approx(-1000.)
        assert mark['leverage'] is None
        assert all(p['entry_price'] is None and p['exposure_x'] is None for p in mark['positions'])
        assert [e['action'] for e in mark['signals']] == ['open', 'open', 'writeoff', 'writeoff']
        assert all(e['before'] < 0 and e['after'] == 0 for e in mark['signals'][2:])


def test_trigger_waits_for_the_next_print_before_exiting():
    daily, prices, rates, high, low = market('2024-01-01 16:00')
    prices.iloc[-2:] *= 1.10
    high[-2:] *= 1.10
    low[-1] *= 1.10
    before = calculate(daily, prices.iloc[:-1], rates.iloc[:-1], high[:-1], low[:-1])
    after = calculate(daily, prices, rates, high, low)
    for name in before:
        assert_balanced(before[name])
        assert_balanced(after[name])
        assert before[name]['books'][0]['paused']
        assert before[name]['gross'] > after[name]['gross'] > 0.
        assert before[name]['fees'] < after[name]['fees']
        assert before[name]['realized_profit'] == 0 < after[name]['realized_profit']


def test_monday_reduction_reversal_and_weighted_increase(monkeypatch):
    # Three Mondays. The first is a paired long, the second cuts BTC and
    # reverses ETH, and the third increases both positions in the same direction.
    daily, prices, rates, _, _ = market('2024-01-15 08:00')
    prices.loc['2024-01-01':] = [100., 100.]
    prices.loc['2024-01-08':] = [101., 99.]
    prices.loc['2024-01-15':] = [103., 97.]
    daily.loc['2024-01-01':] = prices.loc['2024-01-01':].iloc[::3].values
    rates.loc['2024-01-08 00:00'] = [.0001, .0002]

    def targets(_, index):
        sizes = np.zeros((len(index), 2))
        sizes[index == '2024-01-01'] = [.2, .2]
        sizes[index == '2024-01-08'] = [.1, -.1]
        sizes[index == '2024-01-15'] = [.2, -.2]
        return {r.sizing: sizes for r in RULES.values()}

    monkeypatch.setattr('src.research.calendar_now.signals', targets)
    # Keep the synthetic three-Monday schedule identical for each sleeve.
    # The fixture jumps to a new price scale on Jan 1, so a real volatility
    # adjustment here would mix an increase and a reduction in different books.
    monkeypatch.setattr('src.research.calendar_now.adaptive_signals', lambda d, i, sizes: sizes)

    def monday(day):
        p = prices.loc[:day]
        return calculate(daily.loc[:day], p, rates.loc[:day], p.values[:-1], p.values[:-1])

    entered, reduced, added = [monday(day) for day in ['2024-01-01', '2024-01-08', '2024-01-15']]
    for name in entered:
        old, middle, final = entered[name], reduced[name], added[name]
        for mark in (old, middle, final):
            assert_balanced(mark)
        original = old['positions'][0]['units']
        btc, eth = middle['positions']
        assert 0 < btc['units'] < original and eth['units'] < 0
        assert btc['entry_price'] == pytest.approx(100.)
        assert eth['entry_price'] == pytest.approx(99.)
        assert middle['realized_profit'] == pytest.approx(original - btc['units'])
        assert middle['realized_loss'] == pytest.approx(-original)
        assert middle['funding'] == pytest.approx(-original * (.0001 * 101 + .0002 * 99))
        for prev, now in zip(middle['positions'], final['positions']):
            assert abs(now['units']) > abs(prev['units'])
            basis = (prev['units'] * prev['entry_price']
                     + (now['units'] - prev['units']) * now['price'])
            assert now['entry_price'] == pytest.approx(basis / now['units'])
        assert final['realized_profit'] == pytest.approx(middle['realized_profit'])
        assert final['realized_loss'] == pytest.approx(middle['realized_loss'])
        assert [e['action'] for e in final['signals']] == [
            'open', 'open', 'reduce', 'flip', 'increase', 'increase']
        assert final['signals'][:4] == middle['signals']
        held = dict.fromkeys(SYMBOLS, 0.)
        for event, day in zip(final['signals'], (1, 1, 8, 8, 15, 15), strict=True):
            stamp = pd.Timestamp(year=2024, month=1, day=day, tz='UTC')
            assert event['at_ms'] == stamp.value // 1_000_000
            assert event['price'] == prices.loc[stamp, event['symbol']]
            assert event['before'] == held[event['symbol']]
            held[event['symbol']] = event['after']
        assert held == {p['symbol']: p['units'] for p in final['positions']}


def test_changes_ignore_hold_noise_and_zero_weight_sleeves():
    stamps = pd.date_range('2024-01-01', periods=4, freq='8h', tz='UTC')
    inventory = [
        (np.array([100., 20.]), np.zeros(2), np.array([[size, 0.], [1., 1.]]),
         np.array([False, True]))
        for size in (-2., -2.+1e-14, -2., 0.)]
    changes = _position_changes(stamps, inventory, np.array([1., 0.]))
    assert [s['action'] for s in changes] == ['open', 'close']
    assert changes[-1] == {'symbol': 'BTCUSDT', 'at_ms': stamps[-1].value // 1_000_000,
                           'action': 'close', 'before': -2., 'after': 0., 'price': 100.}


def test_reject_misaligned_or_incomplete_inputs():
    daily, prices, rates, high, low = market()
    with pytest.raises(ValueError, match='only completed'):
        calculate(daily, prices, rates, np.vstack([high, high[-1]]), low)
    with pytest.raises(ValueError, match='settlement'):
        i = prices.index.get_loc(pd.Timestamp('2023-03-01 08:00', tz='UTC'))
        calculate(daily, prices.iloc[i:], rates.iloc[i:], high[i:], low[i:])
    with pytest.raises(ValueError, match='warmup'):
        calculate(daily.loc['2023-01-01':], prices, rates, high, low)
    with pytest.raises(ValueError, match='opens disagree'):
        calculate(daily * .99, prices, rates, high, low)
    rates.iloc[-1, 0] = np.nan
    with pytest.raises(ValueError, match='funding'):
        calculate(daily, prices, rates, high, low)

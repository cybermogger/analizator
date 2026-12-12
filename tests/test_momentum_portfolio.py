import numpy as np
import pandas as pd
import pytest

from src.research.momentum_portfolio import (
    SWITCH_COST, covers_switch_cost, features, funding_bucket, simulate, simulate_carry, weights,
)


def test_price_signal_cannot_see_just_closed_or_future_bar():
    index = pd.date_range('2026-07-01', periods=70, freq='4h', tz='UTC')
    prices = pd.DataFrame({'BTC': np.arange(70) + 100., 'ETH': np.arange(70) + 200.}, index=index)
    volume = prices * 2
    funding = volume * 0
    original = features(prices, volume, funding)[1]
    changed = prices.copy()
    changed.iloc[49:] *= 10
    next_result = features(changed, volume, funding)[1]
    np.testing.assert_array_equal(original[:51], next_result[:51])
    assert not np.array_equal(original[51], next_result[51])


def test_buffer_reduces_rotation_without_changing_gross_or_net_exposure():
    scores = np.arange(12, dtype=float)
    previous = weights(scores, np.zeros(12), False)
    scores[9], scores[11] = scores[11], scores[9]
    retained = weights(scores, previous, True)
    assert np.array_equal(retained, previous)
    assert not np.array_equal(weights(scores, previous, False), previous)
    assert retained.sum() == 0
    assert abs(retained).sum() == 1


def test_carry_offsets_common_price_move_and_pays_both_legs():
    market = pd.DataFrame({'BTC': [100., 110.]})
    rates = pd.DataFrame({'BTC': [0.1, 0.001]})
    result = simulate_carry(market, market, rates, market > 0, 1)
    assert result['basis_pnl'] == 0
    assert result['funding'] == pytest.approx(0.66)
    assert result['costs'] == pytest.approx(2.646)
    assert result['pnl'] == pytest.approx(0.66 - 2.646)


def test_small_exchange_funding_timestamp_jitter_stays_in_settlement_bar():
    timestamps = pd.to_datetime(['2026-11-01T08:00:00.005Z'], utc=True)
    assert funding_bucket(timestamps)[0] == pd.Timestamp('2026-11-01 08:00', tz='UTC')


def test_switch_cost_charges_the_exit_and_the_new_entry():
    current = np.array([250., 0.])
    desired = np.array([0., 250.])
    assert not covers_switch_cost(current, desired, np.array([0., .15]), SWITCH_COST)
    assert covers_switch_cost(current, desired, np.array([0., .17]), SWITCH_COST)
    assert not covers_switch_cost(current, desired, np.array([0., .17]), .0064)


def test_switch_filter_keeps_old_units_and_still_closes_at_end():
    index = pd.date_range('2026-12-11', periods=7, freq='4h', tz='UTC')
    prices = pd.DataFrame(100., index=index, columns=list('ABCDEFGH'))
    scores = pd.DataFrame(np.tile(np.arange(8)*.001, (7, 1)), index=index, columns=prices.columns)
    scores.iloc[3:] *= -1
    funding = prices * 0
    baseline = simulate(prices, funding, scores, 'neural_buffer', index[0], index[-1], SWITCH_COST)
    filtered = simulate(prices, funding, scores, 'neural_buffer', index[0], index[-1],
                        SWITCH_COST, switch_gate=True)
    assert filtered['blocked_rebalances'] == 1
    assert filtered['blocked_rotations'] == 1
    assert filtered['blocked_orders'] == 4
    assert filtered['executed_orders'] == 8
    assert filtered['turnover'] == pytest.approx(2000.)
    assert filtered['pnl'] == pytest.approx(-1.60)
    assert filtered['drawdown_percent'] == pytest.approx(.16)
    assert baseline['pnl'] < filtered['pnl']

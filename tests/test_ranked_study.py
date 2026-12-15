"""Synthetic, offline checks for the historical replay and its decision clock."""
import numpy as np
import pandas as pd
import pytest

from src.research import ranked_study as study


def bars(n=400):
    index = pd.date_range('2026-01-01', periods=n, freq='15min', tz='UTC')
    return pd.DataFrame({'open': 100., 'close': 100., 'volume': 10.}, index=index)


def test_fade_waits_for_closed_hour_and_ignores_future_prices():
    alt, btc = bars(), bars()
    alt['close'] += np.sin(np.arange(len(alt))) * .01
    boundary = alt.index[360]
    alt.iloc[356:360, alt.columns.get_loc('volume')] = 25.
    alt.iloc[359, alt.columns.get_loc('close')] = 104.
    expected = study.relative_fade(alt, btc)
    assert expected.loc[boundary] == -1
    assert not expected.iloc[357:360].any()
    assert not expected.iloc[361:364].any()
    features = study.features(alt)
    alt.loc[boundary:, ['close', 'volume']] = [1., 1000.]
    btc.loc[boundary:, 'close'] = 250.
    pd.testing.assert_series_equal(expected.loc[:boundary], study.relative_fade(alt, btc).loc[:boundary])
    pd.testing.assert_frame_equal(features.loc[:boundary], study.features(alt).loc[:boundary])


def test_fade_requires_a_relative_move_and_volume_confirmation():
    alt, btc = bars(), bars()
    alt['close'] += np.cos(np.arange(len(alt))) * .01
    alt.iloc[359, alt.columns.get_loc('close')] = 96.
    assert study.relative_fade(alt, btc).iloc[360] == 0
    alt.iloc[356:360, alt.columns.get_loc('volume')] = 25.
    assert study.relative_fade(alt, btc).iloc[360] == 1
    assert not study.relative_fade(alt, alt).any()


@pytest.mark.parametrize('direction', [1., -1.])
def test_funding_entry_exit_costs_and_marking(direction):
    price = pd.Series([50., 100., 80., 110., 20.])
    carry = pd.Series([0., 5., 6., 8., 50.])
    side = pd.Series([direction, 0., 0., 0., 0.])
    changes = study.marked_changes(price, carry, side, [0], 2, 1, 2., 100.)
    # One unit, including the exit payment but excluding funding at entry.
    np.testing.assert_allclose(changes, [0., -.15, -21*direction, 28*direction-.165, 0.])
    gross, cost = study.outcomes(price, carry, 2, delay=1, stress=2.)
    assert changes.sum() == pytest.approx((direction*gross.iloc[0] - cost.iloc[0])*100)
    with pytest.raises(ValueError, match='Overlapping'):
        study.marked_changes(price, carry, side, [0, 1], 2, 1, 2., 100.)


def test_marked_drawdown_and_months_use_time_of_change():
    index = pd.date_range('2026-10-31 23:30', periods=4, freq='15min', tz='UTC')
    changes = np.array([-.25, -99.75, 120., 30.])
    result = study.marked_summary(changes, index, 50.)
    assert result == dict(mtm_dd_usd=100., mtm_dd_pct=10., best_month='2026-11',
                          month_mtm={'2026-10': -100., '2026-11': 150.},
                          excluding_best_month=-100.)
    with pytest.raises(AssertionError):
        study.marked_summary(changes, index, 49.)


def test_replay_waits_for_exit_and_respects_end_exclusive(monkeypatch):
    data = bars(16)
    data.iloc[2, data.columns.get_loc('open')] = 75.
    monkeypatch.setattr(study, 'SYMBOLS', ['BTCUSDT'])
    monkeypatch.setattr(study, 'PERIODS', {'test': ('2026-01-01', '2026-01-01 03:45')})
    monkeypatch.setattr(study, 'load', lambda *args: (data, data.open * 0))
    monkeypatch.setattr(study, 'candidates', lambda f: {'votes': pd.Series(1, index=f.index)})
    result = study.evaluate(None, ['test'], ['votes'], [1])['test/1/votes']
    # Decisions at 0, 5 and 10. The last exit at index 15 is outside the period.
    assert result['n'] == 2
    assert result['net'] == result['month_mtm']['2026-01'] == -3.
    assert result['closed_dd_usd'] == 3.
    assert result['mtm_dd_usd'] == 250.75
    assert result['mtm_dd_pct'] == 25.075


@pytest.mark.parametrize('args', [{'delay': 0}, {'hours': [0]}, {'stress': float('nan')}])
def test_invalid_execution_settings_fail_before_loading(args):
    with pytest.raises(ValueError):
        study.evaluate(None, ['test'], **args)

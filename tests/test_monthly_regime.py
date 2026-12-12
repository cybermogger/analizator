import numpy as np
import pandas as pd

from src.research.entry_guard import audit_month
from src.research.monthly_portfolio import month
from src.research.monthly_regime import exposure, plans, rolling_choice, summarize


def test_regime_ignores_entry_and_future_prices():
    idx = pd.date_range('2020-01-01', periods=180, tz='UTC')
    rng = np.random.default_rng(42)
    daily = pd.DataFrame(np.exp(rng.normal(0, .027, (len(idx), 2)).cumsum(0)), index=idx)
    stamps = pd.date_range(idx[90], idx[-1], freq='8h')
    at = idx[124]
    assert at.weekday() == 0
    before = plans(daily, stamps)[1]
    daily.loc[at:] *= 10
    after = plans(daily, stamps)[1]
    np.testing.assert_array_equal(before[:, stamps <= at], after[:, stamps <= at])
    assert np.abs(before).max() <= .75
    assert not before[:, (stamps.hour != 0) | (stamps.weekday != 0)].any()


def test_noisy_regime_ramps_btc_and_skips_weak_eth():
    base = np.full((4, 2), .75)
    out = exposure(base, np.array([.1,.1,.1,.3]), np.array([.09,.1,.2,.3]),
                   np.array([.02,.025,.03,.03]), np.array([1.,1.,-1.,1.]), .025, .1)
    np.testing.assert_allclose(out, [[0,0],[-.375,.75],[.75,.75],[.75,.75]])
    assert (base == .75).all()


def test_rolling_choice_excludes_current_and_future_months():
    rows = np.zeros((27, 2, 3))
    rows[:, 1, 0] = 1.
    first = rolling_choice(rows)
    rows[24:, 0, 0] = 120.
    after = rolling_choice(rows)
    assert first[0] == after[0] == 1
    assert after[1] == 0


def test_custom_take_profit_executes_one_bar_later_and_matches_journal():
    idx = pd.date_range('2024-01-01', periods=7, freq='8h', tz='UTC')
    prices = pd.DataFrame({'BTC':[100,115,112,140,140,140,140], 'ETH':100.}, index=idx)
    positions = np.tile([.75,0.], (len(idx),1))
    journal = audit_month(prices, prices*0, positions, idx[0], idx[-1], prices*0, .075, .11)
    assert journal[0]['exit'] == str(idx[2])
    net = month(prices, prices*0, positions[None], np.array([7]), idx[0], idx[-1],
                caps=np.array([[.075,.11,1.]]))[0,0]
    np.testing.assert_allclose(sum(journal[0]['net']), net)
    assert 88 < net < 90


def test_reset_profit_and_compounding_are_distinct():
    report = summarize(np.array([[100.,0.,1.],[-100.,10.,1.]]))
    assert report['net_sum'] == 0 and report['in_band'] == 1
    np.testing.assert_allclose(report['compounded_pct'], -1.)

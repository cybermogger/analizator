import pandas as pd
import pytest

from src.research.daily_trend import targets, replay, SIDE_COST
from src.research.trend_audit import account


def test_order_ignores_today_and_later_prices():
    index = pd.date_range('2024-01-01', periods=60, tz='UTC')
    prices = pd.DataFrame({'BTC': range(100, 160)}, index=index, dtype=float)
    original = targets(prices, 50, True)
    prices.iloc[51:] = 1.
    changed = targets(prices, 50, True)
    assert changed.iloc[51, 0] == original.iloc[51, 0] == .25
    assert changed.iloc[52, 0] == -.25
    assert targets(prices, 50, False).iloc[52, 0] == 0


def test_settlement_funding_and_costs_match_flat_daily_market():
    index = pd.date_range('2024-01-01', periods=7, freq='8h', tz='UTC')
    prices = pd.DataFrame({'BTC': 100.}, index=index)
    rates = prices * 0.00001
    rates.iloc[0] = .5
    signals = prices * .0025
    start, end = '2024-01-01', '2024-01-03'
    audit = account(prices, rates, signals, start, end)
    daily = replay(prices.iloc[::3], rates.iloc[::3]*3, signals, start, end)
    assert audit['funding'] == pytest.approx(-1.5)
    assert audit['net'] == pytest.approx(-1.5 - SIDE_COST * 500)
    assert daily['net'] == pytest.approx(audit['net'])
    assert audit['journal'][-1]['quantities'] == [0.]


def test_short_receives_funding_and_drawdown_includes_open_trade():
    index = pd.date_range('2024-01-01', periods=4, freq='8h', tz='UTC')
    prices = pd.DataFrame({'BTC': [100., 120., 95., 100.]}, index=index)
    rates = prices * 0
    rates.iloc[1] = .001
    result = account(prices, rates, prices*0-.25, '2024-01-01', '2024-01-02')
    assert result['funding'] == pytest.approx(.3)
    assert result['drawdown_pct'] == pytest.approx(4.99)

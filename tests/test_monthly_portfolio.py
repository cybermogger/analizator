import numpy as np
import pandas as pd
import pytest

from src.research.monthly_portfolio import month
from src.research.trend_audit import account


def test_monthly_reset_matches_existing_weekly_account():
    dates = pd.date_range('2026-11-01', '2026-12-01', freq='8h', tz='UTC')
    prices = pd.DataFrame({'BTC': np.linspace(95, 102, len(dates)),
                           'ETH': np.linspace(120, 97, len(dates))}, index=dates)
    rates = prices * .000001
    signals = prices * 0 + [.25, -.25]
    reference = account(prices, rates, signals, '2026-11-01', '2026-12-01')
    result = month(prices, rates, signals.values[None], np.array([7]), dates[0], dates[-1])
    assert result[0] == pytest.approx([reference['net'], reference['drawdown_pct'], reference['costs']])


def test_limit_waits_for_next_open_and_no_reentry():
    dates = pd.date_range('2024-01-01', periods=7, freq='8h', tz='UTC')
    prices = pd.DataFrame({'BTC': [100., 125., 120., 150., 170., 175., 180.]}, index=dates)
    result = month(prices, prices*0, np.full((1, 7, 1), .25), np.array([1]),
                   dates[0], dates[-1], caps=np.array([[.03, .05, .02]]))
    assert result[0, 0] == pytest.approx(50 - 550*.0008)

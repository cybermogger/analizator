import numpy as np
import pandas as pd
import pytest

from src.research.weekly_momentum import weekly_targets
from src.research.trend_audit import account


def test_prior_opens_only_and_fixed_exposure():
    prices = pd.DataFrame({'BTC': np.arange(60) + 10., 'ETH': 100. - np.arange(60)})
    prices.iloc[36:] = [1., 200.]
    result = weekly_targets(prices)
    assert result.iloc[36].tolist() == [.25, -.25]
    assert result.iloc[37].tolist() == [-.25, .25]
    assert result.iloc[:36].isna().all().all()


def test_waits_until_chosen_weekday_and_closes_at_end():
    index = pd.date_range('2024-01-01', periods=7, freq='8h', tz='UTC')
    prices = pd.DataFrame({'BTC': [100., 110., 130., 200., 210., 220., 220.]}, index=index)
    rates = prices * 0
    result = account(prices, rates, prices*0+.25, '2024-01-01', '2024-01-03', weekday=1)
    assert result['net'] == pytest.approx(25 - (250 + 275)*.0008)
    assert result['journal'][-1]['quantities'] == [0.]

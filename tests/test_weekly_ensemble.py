import numpy as np
import pandas as pd

from src.research.weekly_ensemble import ensemble_targets


def test_votes_can_cancel_and_cannot_see_execution_open():
    prices = pd.DataFrame({'BTC': np.full(70, 100.)})
    for days in (21, 31, 41):
        prices.iloc[65-days] = 99
    for days in (22, 29, 35):
        prices.iloc[65-days] = 101
    prices.iloc[66:] = 500
    assert ensemble_targets(prices).iloc[66, 0] == 0
    prices.iloc[65-22] = 99
    prices.iloc[65-29] = 99
    assert ensemble_targets(prices).iloc[66, 0] == .25


def test_volatility_pause_is_per_asset_and_uses_prior_data():
    prices = pd.DataFrame({'BTC': np.exp(np.arange(70)*.001), 'ETH': np.exp(-np.arange(70)*.001)})
    prices.loc[60, 'ETH'] *= 1.5
    signals = ensemble_targets(prices)
    assert signals.iloc[60].tolist() == [.25, -.25]
    assert signals.iloc[61].tolist() == [.25, 0]
    assert signals.iloc[:57].isna().all().all()

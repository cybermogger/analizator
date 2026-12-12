import numpy as np
import pandas as pd

from src.research.entry_guard import build_features, guard_masks, walk_forward


def test_guard_uses_only_pre_entry_history_and_leaves_eth_alone():
    dates = pd.date_range('2021-01-01', periods=120, tz='UTC')
    prices = pd.DataFrame({'BTC': 100 + np.arange(120)%2, 'ETH': 200 + np.arange(120)}, index=dates)
    positions = prices * 0 + .75
    funding = prices * 0
    at = dates[90:91]
    def gate():
        features = build_features(prices, funding, at, positions)
        return guard_masks(features, np.ones((1,2)))['btc_only_21_0.3_0.0']
    np.testing.assert_array_equal(gate(), [[0.,1.]])
    prices.iloc[90:] *= 100
    np.testing.assert_array_equal(gate(), [[0.,1.]])


def test_monthly_fit_cannot_use_outcomes_inside_prediction_month():
    idx = pd.date_range('2021-01-01', '2022-03-01', freq='8h', tz='UTC')
    rng = np.random.default_rng(42)
    prices = pd.DataFrame(np.exp(rng.normal(0,.01,(len(idx),2)).cumsum(axis=0)), index=idx)
    dates = idx[(idx.weekday == 0) & (idx.hour == 0)]
    features = {'x': rng.normal(size=(len(dates),2))}
    bounds = pd.date_range('2022-02-01','2022-03-01',freq='MS',tz='UTC')
    def predict():
        return walk_forward(features, prices, prices*0, np.ones((len(dates),2)), dates, bounds)
    before = predict()
    prices.loc[bounds[0]:] *= 10
    np.testing.assert_array_equal(before, predict())
    assert (before != .5).any()

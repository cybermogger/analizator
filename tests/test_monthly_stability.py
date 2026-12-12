import numpy as np
import pandas as pd

from src.research.monthly_stability import prepare, stats
from src.research.monthly_overlay import select


def test_target_frequency_distinguishes_overshoot_loss_and_flat():
    rows = np.zeros((6, 3))
    rows[:, 0] = [-10, 0, 99, 100, 200, 201]
    metrics = stats(rows)
    assert (metrics['flat'], metrics['losses'], metrics['positive']) == (1, 1, 4)
    assert (metrics['at_least_10'], metrics['in_band'], metrics['above_20']) == (3, 2, 1)


def test_overlay_ignores_outlier_and_prefers_regular_wins():
    rows = np.zeros((12, 54, 3))
    rows[0, :27, 0] = 10000
    rows[:, 27:, 0] = 110
    assert select(rows) >= 27


def test_exposure_ignores_current_and_later_prices():
    days = pd.date_range('2021-01-01', periods=120, tz='UTC')
    daily = pd.DataFrame({'BTC': np.exp(np.arange(120)*.01)}, index=days)
    config = [('momentum_28d_every_3d', .5, 3., .05, .1, .12, .04)]
    original = prepare(daily, daily.iloc[90:], config)[0]
    daily.iloc[100:] *= .1
    changed = prepare(daily, daily.iloc[90:], config)[0]
    np.testing.assert_array_equal(original[:, :11], changed[:, :11])
    assert changed[0, 11, 0] != original[0, 11, 0]

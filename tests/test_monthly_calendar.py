import numpy as np
import pandas as pd
import pytest

from src.research.monthly_calendar import (PORTFOLIOS, RULES, START, NINE, allocations,
    boundaries, continuous_dd, distribution, portfolio)
from src.research.monthly_adaptive import weights


def test_compare_every_start_with_equal_month_counts():
    for offset in range(28):
        stamps = boundaries(offset)
        assert stamps[START].strftime('%Y-%m') == '2024-01'
        assert (stamps.day == offset+1).all()
        assert stamps[START+34].strftime('%Y-%m') == '2026-11'
        assert stamps[-1] <= pd.Timestamp('2026-12-01',tz='UTC')
    with pytest.raises(ValueError):
        boundaries(28)


def test_allocations_funded_and_known_before_boundary():
    pnl = np.arange(20,dtype=float)+10
    for parts in PORTFOLIOS.values():
        actual = allocations(pnl,parts)
        altered = pnl.copy()
        altered[12:] = -100.
        np.testing.assert_array_equal(actual[:14],allocations(altered,parts)[:14])
        np.testing.assert_allclose(actual.sum(axis=1),1.)
        assert actual.min() >= 0
    dual = allocations(pnl,PORTFOLIOS['dual'])
    np.testing.assert_allclose(dual[-1],[.1,0.,.27,.63,0.,0.])
    np.testing.assert_allclose(allocations(pnl,PORTFOLIOS['previous'])[:,1],weights(pnl,NINE))
    with pytest.raises(ValueError):
        allocations(pnl,[('long7',1.1,NINE)])


def test_wiped_account_loses_only_its_funded_share():
    panel = np.zeros((2,len(RULES),6))
    panel[0,1,[0,4]] = [-1000,1]
    panel[1,2,[0,4]] = [-1000,1]
    panel[:,0,0] = 100.
    panel[:,0,2] = 4.
    trace = np.full((2,2,len(RULES),3),1000.)
    trace[-1] += panel[:,:,0,None]
    cash = allocations(np.zeros(2),PORTFOLIOS['static'])
    rows, curves, wipes = portfolio(trace,panel,cash)
    np.testing.assert_allclose(rows[:,0],[-175.,75.])
    np.testing.assert_allclose(rows[:,1],[17.5,0.])
    np.testing.assert_allclose(rows[:,2],[3.,3.])
    np.testing.assert_array_equal(wipes,[1,0])
    assert not rows[:,4].any()
    assert continuous_dd(curves) == pytest.approx(17.5)


def test_overlapping_monthly_losses_share_running_peak():
    assert continuous_dd(np.array([[1000.,800.],[1000.,750.]])) == pytest.approx(40.)


def test_arithmetic_profit_does_not_count_as_geometric_win():
    r = dict(mean=75.,median=105.,geometric_pct=-2.,continuous_dd=60.,worst=-550.,losses=1,wiped_months=0)
    summary = distribution([r,dict(r,geometric_pct=5.)])
    assert summary['positive_starts'] == 1
    assert summary['geometric_pct']['min'] == -2.

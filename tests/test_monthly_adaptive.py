import numpy as np
import pandas as pd
import pytest

from src.research.monthly_adaptive import (
    Allocation, OLD, blend, choose, combine, continuous, diagnostics, grid, signals, weights,
)


def test_one_unused_month_before_allocation():
    prior = np.array([3., 1., -1., 2., -2., 1., 3., 1., 2., 1., 3., 1.])
    for name in ('wins','consistency'):
        policy = Allocation(name, 4, .10,.90)
        result = weights(prior,policy)
        assert np.all(result[:5] == .10)
        altered = prior.copy()
        altered[5:] = -100.
        np.testing.assert_allclose(weights(altered,policy)[:7],result[:7])
        assert result[8] != weights(altered,policy)[8]
        assert result.min() >= .1 and result.max() <= .9


def test_training_rejects_later_data_and_bad_years():
    panel = np.full((35,1,3), 10.)
    panel[:,:,1:] = 110.
    panel[12:24,:,1] = -1.
    panel[25,:,2] = -410.
    assert choose(panel,panel,(400,500)) == {'prior_400':(0,0),'prior_500':(0,2)}
    with pytest.raises(ValueError):
        choose(panel[:-1],panel[:-1])


def test_blend_allocates_without_cross_funding():
    rows = np.zeros((2,2,6))
    rows[:,:,0] = [[100.,-1000.],[10.,200.]]
    rows[0,1,4] = 1
    w = weights(rows[:,0,0],OLD)
    trace = np.full((2,2,2,3),1000.)
    trace[1] += rows[:,:,0,None]
    merged = combine(trace,rows,w)
    np.testing.assert_allclose(merged[:,0],[-175.,57.5])
    np.testing.assert_allclose(merged[:,0],blend(rows,[OLD])[:,0,0])
    assert not merged[:,4].any()


def test_drawdown_can_cross_a_calendar_boundary():
    trace = np.full((3,2,2,3),1000.)
    trace[1:,0] = 800.
    trace[1:,1] = 750.
    assert continuous(trace,np.array([.25,.5])) == pytest.approx(40.)


def test_signal_volatility_never_uses_same_day_bars():
    dates = pd.date_range('2023-01-01',periods=250,tz='UTC')
    rng = np.random.default_rng(134)
    p = pd.DataFrame(np.exp(rng.normal(0,.025,(250,2)).cumsum(0)),index=dates)
    stamps = pd.date_range(dates[100],dates[-1],freq='8h')
    at = dates[204]
    assert at.weekday() == 0
    before = signals(p,stamps)
    p.loc[at:] *= 10.
    after = signals(p,stamps)
    configs,policies = grid()
    assert len(set(configs)) == len(configs)
    assert len(set(policies)) == len(policies)
    for name in {c.sizing for c in configs}:
        np.testing.assert_array_equal(before[name][stamps<=at],after[name][stamps<=at])
        assert np.abs(before[name]).sum(axis=1).max() <= 1+1e-10


def test_maximum_is_separate_from_offset_screen():
    pnl = np.full((71,1,2),100.)
    pnl[36:,:,1] = 500.
    shifted = pnl[:-1].copy()
    shifted[36:,:,1] = -600.
    selection = diagnostics([pnl,pnl,shifted])
    assert selection['hindsight'] == (0,1)
    assert selection['screened'] == selection['maximin'] == (0,0)

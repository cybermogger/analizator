import numpy as np
import pandas as pd

from src.research.monthly_portfolio import month
from src.research.monthly_upside import BASE, Rule, combine, pick, replay, styles, train_split


def sample():
    idx = pd.date_range('2024-01-01', periods=10, freq='8h', tz='UTC')
    p = pd.DataFrame({'BTC':[100,116,112,120,115,130,110,140,110,100], 'ETH':100.},index=idx)
    weights = np.zeros_like(p.values)
    weights[0] = [.5,-.5]
    return p, {'original':weights}, idx[[0,-1]]


def test_upside_matches_original_engine_with_funding_and_lagged_exit():
    p,signals,bounds = sample()
    f = p*.000001
    out = replay(p,f,p.values[:-1],p.values[:-1],signals,[BASE],bounds)
    expected = month(p,f,signals['original'][None]*1.5,np.array([7]),*bounds,
                     caps=np.array([[.075,.11,1.]]))
    np.testing.assert_allclose(out[0,:,:3],expected,atol=1e-10)
    assert 85 < out[0,0,0] < 90


def test_intrabar_breach_stays_flat_and_sleeve_does_not_spend_other_funds():
    p,signals,bounds = sample()
    lo = p.values[:-1].copy()
    lo[0,0] = 45.
    trace = []
    rows = replay(p,p*0,p.values[:-1],lo,signals,[BASE,Rule('original',4,1,1)],bounds,trace=trace)
    assert rows[0,1,0] == -1000 and rows[0,1,4] == 1
    assert rows[0,0,4] == 0
    blended = combine(trace,rows,.25)
    np.testing.assert_allclose(blended[0,0],.75*rows[0,0,0]-250)
    assert 0 < blended[0,1] < blended[0,3] < 100
    assert all(t[0,1,0] == 0 for t in trace[1:])


def test_delayed_entry_does_not_receive_earlier_price_move():
    p,signals,bounds = sample()
    p.iloc[1:,0] = 116.
    result = replay(p,p*0,p.values[:-1],p.values[:-1],signals,[BASE],bounds,delay=1)
    assert -3 < result[0,0,0] < 0


def test_rule_selection_excludes_insolvent_and_high_drawdown():
    history = np.zeros((3,3,6))
    history[:,:,0] = [10.,200.,300.]
    history[0,1,3] = 65.
    history[1,2,4] = 1.
    assert pick(history) == 0


def test_training_rejects_negative_year_despite_larger_average():
    history = np.zeros((24,3,6))
    history[:,:,0] = [10.,30.,500.]
    history[:12,2,0] = -200.
    assert train_split(history) == (1,.5)
    with np.testing.assert_raises(ValueError):
        train_split(history[:-1])


def test_sizing_is_causal_and_bounded():
    dates = pd.date_range('2023-01-01',periods=250,tz='UTC')
    rng = np.random.default_rng(134)
    p = pd.DataFrame(np.exp(rng.normal(0,.025,(250,2)).cumsum(0)),index=dates)
    stamps = pd.date_range(dates[100],dates[-1],freq='8h')
    at = dates[204]
    assert at.weekday() == 0
    before = styles(p, stamps)
    p.loc[at:] *= 10.
    after = styles(p, stamps)
    for key, weight in before.items():
        np.testing.assert_array_equal(weight[stamps<=at],after[key][stamps<=at])
        assert np.abs(weight).sum(axis=1).max() <= 1+1e-10

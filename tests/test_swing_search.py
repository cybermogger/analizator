import numpy as np
import pytest

from src.research.swing_search import exit_trade, capital


def test_trailing_stop_uses_current_high_only_on_next_bar():
    data=dict(open=np.array([100.,100.]),high=np.array([110.,101.]),
              low=np.array([99.,98.]),close=np.array([100.,99.]))
    end,price,reason=exit_trade(data,0,1,.05,.20,2,True)
    assert end==1 and reason=="SL_GAP" and price==100.


def test_stop_and_target_same_bar_prioritizes_stop():
    data=dict(open=np.array([100.]),high=np.array([110.]),
              low=np.array([90.]),close=np.array([105.]))
    assert exit_trade(data,0,1,.03,.03,1,True)==(0,97.,"SL_AMBIGUOUS")


def test_account_profit_reconciles_and_capacity_is_bounded():
    row=dict(entry_at_ms=1,exit_at_ms=10,net_return=.03,planned_risk=.159,
             liquidity_cap=100000,fees=.001,spread=.0002,slippage=.0004)
    orders=[dict(row,symbol=str(i)) for i in range(6)]
    stats,fills=capital(orders)
    assert len(fills)==4 and stats["skipped_capacity"]==2
    assert sum(p["margin"] for p in fills)<=4000
    assert stats["final_equity"]==pytest.approx(10000+sum(p["pnl"] for p in fills))
    assert capital(orders,2)[0]["profit"]<stats["profit"]

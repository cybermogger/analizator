import numpy as np

from src.research.breakout_filters import entry_features, generate


def data(n=1800):
    rng=np.random.default_rng(16)
    close=100*np.exp(np.cumsum(rng.normal(.00001,.001,n)))
    return dict(open=close.copy(),close=close.copy(),high=close+.05,low=close-.05,
                volume=np.full(n,100.),open_time=np.arange(n)*300_000,
                close_time=np.arange(n)*300_000+299_999,funding_time=np.array([0]),
                funding_rate=np.array([.0001]))


def test_filters_use_only_closed_past_and_current_bars():
    bars=data()
    first=entry_features(bars)
    for key in ("open","high","low","close","volume"):
        bars[key][1200:]*=2
    second=entry_features(bars)
    for key in first:
        np.testing.assert_equal(first[key][:1200],second[key][:1200])


def test_breakout_level_excludes_current_high():
    bars=data()
    bars["close"][700]=max(bars["high"][412:700])+1
    bars["high"][700]=bars["close"][700]+.5
    assert entry_features(bars)["side"][700]==1


def test_impossible_efficiency_requirement_produces_no_trades():
    bars=data()
    filters=dict(efficiency=2.,volume=0.,btc=False,confirmed=False)
    assert generate({"BTCUSDT":bars},filters)==[]

"""Causality, execution accounting and dashboard parity for the 72-hour experiment."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.dashboard.relative import HOUR, QUARTER, relative_watch
from src.research import market72 as study
from src.service.relative_feed import BASES


BOUNDARY = 500_000 * HOUR
ENTRY = BOUNDARY + QUARTER


def hourly(n=499, direction=1, spikes=(498,), width=len(BASES)):
    """A broad trend, small relative noise and isolated opposite moves in ETH."""
    t = np.arange(n)[:, None]
    close = 100 * np.exp(.001 * direction * t + .0002 * np.sin(.8*t + np.arange(width)))
    volume = np.full_like(close, 10.)
    for i in spikes:
        close[i, 1] *= np.exp(-.12 * direction)
        volume[i, 1] = 25.
    return close, volume


def dashboard(**kwargs):
    p, v = hourly(**kwargs)
    series = {
        base: [SimpleNamespace(open_time_ms=BOUNDARY-(len(p)-i)*HOUR, closed=True, interval='1h',
                               close=p[i, j], volume=v[i, j]) for i in range(len(p))]
        for j, base in enumerate(BASES)
    }
    ids = {base: base+'-perp' for base in BASES}
    feed = SimpleNamespace(contracts=lambda: ids, histories=lambda now: series)
    quote = dict(received_at_ms=ENTRY, exchange_time_ms=ENTRY, expires_at_ms=ENTRY+30_000,
                 instrument_id=ids['ETH'], market_type='perpetual', base='ETH', quote='USDT',
                 venue='binance-usdm', bid=100., ask=100.01)
    return feed, {ids['ETH']: quote}


def eth_row(feed, quotes, now=ENTRY):
    result = relative_watch(feed, quotes, now, market72=True)
    assert result['status'] == 'observed'
    assert all(row['base'] != 'BTC' for row in result['rows'])
    return next(row for row in result['rows'] if row['base'] == 'ETH')


@pytest.mark.parametrize('direction,side', [(1, 'long'), (-1, 'short')])
def test_ready_setup_matches_independent_causal_votes_and_risk(direction, side):
    prices, volume = hourly(direction=direction)
    values = study.signals(prices, volume)
    score = sum(np.sign(prices[-1] - prices[-1-lag]).sum() for lag in (72, 168, 336))
    spread = np.log(prices[:, 1]/prices[:, 0])
    sigma = np.std(np.diff(spread[-37:-4]), ddof=1)
    z = (spread[-1]-spread[-5])/(2*sigma)
    risk = np.std(np.diff(np.log(prices[-169:, 1])), ddof=1)*np.sqrt(24.)
    assert values['score'][-1] == score and direction*score > 0
    assert values['z'][-1, 1] == pytest.approx(z)
    assert values['risk'][-1, 1] == pytest.approx(risk)
    assert 0 < .03/risk < 1.
    assert values['target'][-1, 1] == pytest.approx(direction*.03/risk)
    assert not values['target'][:, 0].any()
    feed, quotes = dashboard(direction=direction)
    assert relative_watch(feed, quotes, ENTRY, market72=True)['score'] == score
    row = eth_row(feed, quotes)
    assert row['state'] == 'ready' and row['side'] == side
    assert row['decision_ms'] == BOUNDARY and row['expires_at_ms'] == ENTRY+30_000
    assert row['volume_ratio'] == 2.5
    assert row['notional'] == pytest.approx((1000/12)*(.03/risk))
    assert row['risk_pct'] == pytest.approx(risk*100)


def test_future_prices_and_volume_do_not_change_any_earlier_decision():
    p, v = hourly(n=560, spikes=(336, 490))
    before = study.signals(p, v)
    assert not before['score'][:336].any() and not before['target'][:336].any()
    assert before['target'][336, 1] > 0 and before['target'][490, 1] > 0
    p[491:] *= 10.
    v[491:] *= 50.
    after = study.signals(p, v)
    for key in before:
        np.testing.assert_array_equal(before[key][:491], after[key][:491])


def test_tied_votes_and_wrong_direction_are_filtered():
    p, v = hourly()
    # Six uptrends and six downtrends, including BTC in the market vote.
    p[:, 6:] = 10_000 / p[:, 6:]
    p[-1, 1] = p[-5, 1]*.98
    values = study.signals(p, v)
    assert values['score'][-1] == 0
    assert values['shock'][-1, 1] and not values['admitted'][-1, 1]
    feed, quotes = dashboard()
    feed.histories(ENTRY)['ETH'][-1].close *= np.exp(.24)
    row = eth_row(feed, quotes)
    assert row['shock'] and row['filtered'] and row['state'] == 'market'
    assert row['side'] == 'short'


def test_low_volatility_caps_slot_and_zero_median_cannot_trigger():
    p, v = hourly()
    p[-1, 1] = p[-5, 1]*.98
    result = study.signals(p, v)
    assert result['size'][-1, 1] == result['target'][-1, 1] == 1.
    v[-33:-1, 1] = 0.
    assert not study.signals(p, v)['shock'][-1, 1]


@pytest.mark.parametrize('distance, state', [(72, 'cooldown'), (73, 'ready')])
def test_block_includes_delayed_entry_and_does_not_require_manual_trade(distance, state):
    spikes = (498-distance, 498)
    result = study.signals(*hourly(spikes=spikes))
    assert result['admitted'][-1, 1] and result['target'][spikes[0], 1] > 0
    assert bool(result['blocked'][-1, 1]) == (distance == 72)
    assert bool(result['target'][-1, 1]) == (distance == 73)
    assert not result['blocked'][-1, 2:].any()
    assert eth_row(*dashboard(spikes=spikes))['state'] == state


def test_ambiguous_prior_setup_chain_requires_quiet_history():
    feed, quotes = dashboard(spikes=(350, 410, 470, 498))
    row = eth_row(feed, quotes)
    assert row['uncertain'] and row['state'] == 'history'


@pytest.mark.parametrize('fault', ['missing', 'contract', 'short', 'gap', 'live', 'wrong_tf', 'nan'])
def test_incomplete_or_corrupt_market_has_no_rows(fault):
    feed, quotes = dashboard()
    histories = feed.histories(ENTRY)
    bars = histories['DOT']
    if fault == 'missing':
        del histories['DOT']
    elif fault == 'contract':
        del feed.contracts()['DOT']
    elif fault == 'short':
        histories['DOT'] = bars[-408:]
    elif fault == 'gap':
        bars[-40].open_time_ms -= HOUR
    elif fault == 'live':
        bars[-1].closed = False
    elif fault == 'wrong_tf':
        bars[-4].interval = '15m'
    else:
        bars[0].close = np.nan
    state = relative_watch(feed, quotes, ENTRY, market72=True)
    assert state['status'] == 'loading' and state['rows'] == []


def test_hourly_confirmation_still_needs_timely_executable_quote():
    feed, quotes = dashboard()
    assert eth_row(feed, quotes, ENTRY-1)['state'] == 'pending'
    assert eth_row(feed, {}, ENTRY)['state'] == 'no_quote'
    assert eth_row(feed, quotes, ENTRY+QUARTER)['state'] == 'expired'
    quotes['ETH-perp']['ask'] = 101.
    assert eth_row(feed, quotes)['state'] == 'spread'


def annual():
    times = np.arange(np.datetime64('2026-01-01', 'ms'), np.datetime64('2026-12-14', 'ms'),
                      np.timedelta64(15, 'm'))
    price, volume = hourly(n=len(times)//4, spikes=(498, len(times)//4-2), width=3)
    close = price.repeat(4, axis=0)
    return dict(times=times, symbols=['BTCUSDT', 'ETHUSDT', 'BNBUSDT'],
                open=np.full_like(close, 100.), close=close, volume=volume.repeat(4, axis=0),
                carry=np.zeros_like(close))


@pytest.mark.parametrize('fault', ['hole', 'shift', 'symbol', 'nan', 'shape', 'price',
                                   'close', 'volume', 'no_btc_first', 'duplicate'])
def test_replay_rejects_bad_quarter_hour_panel(fault):
    panel = annual()
    symbols = BASES[:3]
    if fault == 'hole':
        panel['times'] = panel['times'][:-1]
    elif fault == 'shift':
        panel['times'][15] += np.timedelta64(1, 'm')
    elif fault == 'symbol':
        panel['symbols'].reverse()
    elif fault == 'nan':
        panel['carry'][100, 1] = np.nan
    elif fault == 'shape':
        panel['volume'] = panel['volume'][:, :-1]
    elif fault == 'close':
        panel['close'][0, 1] = -1.  # Discarded by the hourly close selector.
    elif fault == 'volume':
        panel['volume'][0, 1] = -1.  # Hourly sum remains positive.
    elif fault in ('no_btc_first', 'duplicate'):
        symbols = ('ETH', 'BTC', 'BNB') if fault == 'no_btc_first' else ('BTC', 'ETH', 'ETH')
        panel['symbols'] = [s + 'USDT' for s in symbols]
    else:
        panel['open'][0, 0] = 0.
    with pytest.raises(ValueError):
        study.validate(panel, 2026, symbols)


@pytest.mark.parametrize('delay,multiplier', [(1, 1.), (2, 2.)])
def test_exact_72h_journal_after_entry_funding_and_costs(delay, multiplier):
    panel = annual()
    decision = (498+1)*4
    entry, exit_ = decision+delay, decision+delay+72*4
    panel['open'][entry+1, 1] = 80.
    panel['open'][exit_, 1] = 105.
    panel['carry'][entry:, 1] = 5.
    panel['carry'][exit_:, 1] += 1.
    summary, trades = study.replay(panel, 2026, BASES[:3], delay=delay, multiplier=multiplier)
    # The second opportunity would mature outside the observation interval.
    assert summary['trades'] == len(trades) == 1
    trade = trades.iloc[0]
    assert trade.symbol == 'ETH' and 0 < trade.notional <= 1000/12
    assert trade.decision == pd.Timestamp(panel['times'][decision], tz='UTC')
    assert trade.entry - trade.decision == pd.Timedelta(minutes=15*delay)
    assert trade.exit - trade.entry == pd.Timedelta(hours=72)
    quantity = trade.notional / 100
    assert trade.gross == pytest.approx(quantity*5)
    assert trade.funding == pytest.approx(-quantity)
    assert trade.fees == pytest.approx(quantity*205*.00075*multiplier)
    assert summary['net'] == round(quantity*4 - trade.fees, 2)
    assert summary['mtm_dd_usd'] == round(quantity*(20+100*.00075*multiplier), 2)

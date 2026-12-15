from types import SimpleNamespace as NS

import pytest

from src.dashboard.relative import HOUR, QUARTER, _points, relative_watch

END = HOUR * 500_000
ENTRY = END + QUARTER


def bars(n=37, *, btc=False, up=True):
    return [NS(interval='1h', closed=True, open_time_ms=END - (n-i)*HOUR,
               close=100 if btc else (100+(.1 if i%2 else 0)) if i<n-1 else (104 if up else 96),
               volume=20 if i==n-1 else 10) for i in range(n)]


def sample(now, *, up=True):
    series = {'BTC': bars(btc=True), 'SOL': bars(up=up)}
    feed = NS(contracts=lambda: {'SOL':'test'}, histories=lambda _:series)
    quote = dict(received_at_ms=now, exchange_time_ms=now, expires_at_ms=now+30000,
                 instrument_id='test', market_type='perpetual', base='SOL', quote='USDT',
                 venue='binance-usdm', bid=104., ask=104.01)
    return feed, quote


@pytest.mark.parametrize('up,side', [(True,'short'), (False,'long')])
def test_relative_direction_and_volume(up, side):
    feed, q = sample(ENTRY, up=up)
    row, = relative_watch(feed, {'test':q}, ENTRY)['rows']
    assert row['state']=='ready' and row['side']==side
    assert row['volume_ratio']==2 and row['expires_at_ms']==ENTRY+30000
    feed.histories(ENTRY)['SOL'][-1].volume=19.99
    assert relative_watch(feed, {'test':q}, ENTRY)['rows'][0]['state']=='quiet'


@pytest.mark.parametrize('delay,expected', [(-1,'pending'),(0,'ready'),(QUARTER-1,'ready'),(QUARTER,'expired')])
def test_entry_window(delay, expected):
    now=ENTRY+delay
    feed, q = sample(now)
    row, = relative_watch(feed, {'test':q}, now)['rows']
    assert row['state']==expected and row['expires_at_ms']<=ENTRY+QUARTER


@pytest.mark.parametrize('change', [dict(venue='other'),dict(base='ETC'),dict(market_type='spot'),
    dict(received_at_ms=ENTRY-1),dict(exchange_time_ms=ENTRY-1),dict(expires_at_ms=ENTRY)])
def test_wrong_or_early_quote(change):
    feed, q = sample(ENTRY)
    row, = relative_watch(feed, {'test':dict(q, **change)}, ENTRY)['rows']
    assert row['state']=='no_quote'


def test_spread_and_missing_btc():
    feed, q = sample(ENTRY)
    q['ask']=105.
    assert relative_watch(feed, {'test':q}, ENTRY)['rows'][0]['state']=='spread'
    del feed.histories(ENTRY)['BTC']
    assert relative_watch(feed, {'test':q}, ENTRY)['rows']==[]


def test_bad_hours_and_zero_variance_are_not_signals():
    b=bars(btc=True)
    assert _points(b, b, END) is None
    a=bars()
    a[-1].closed=False
    assert _points(a,b,END) is None
    a=bars()
    a[-5].open_time_ms+=1
    assert _points(a,b,END) is None


def test_one_position_per_contract_even_on_restart():
    a=bars(42)
    a[-3].close=104.
    a[-3].volume=23.
    current=_points(a,bars(42,btc=True),END)
    assert current['shock'] and current['cooldown']

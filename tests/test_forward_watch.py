"""Paperless observation runs against synthetic, time-stamped quotes only."""
from types import SimpleNamespace as NS

import pytest

from src.data.storage import SQLiteStorage
from src.dashboard.relative import HOUR, QUARTER
from src.service.forward_watch import ForwardWatch

DECISION = 500000 * HOUR
ENTRY = DECISION + QUARTER


@pytest.fixture
def recorder():
    store = SQLiteStorage(':memory:')
    try:
        yield ForwardWatch(store, None)
    finally:
        store.close()


def quotes(at, bid=100., **changes):
    q = dict(instrument_id='test', market_type='perpetual', base='ETH', quote='USDT',
             venue='binance-usdm', bid=bid, ask=bid+.01, received_at_ms=at,
             exchange_time_ms=at, expires_at_ms=at+30000)
    return {'test': dict(q, **changes)}


def watch(state='ready', side='long'):
    row = dict(base='ETH', instrument_id='test', side=side, state=state, notional=40.)
    return dict(decision_ms=DECISION, rows=[row]+[dict(state='quiet') for _ in range(10)],
                status='observed')


@pytest.mark.parametrize('method,hours', [('market72',72), ('relative',24)])
@pytest.mark.parametrize('side', ['short','long'])
def test_forward_prices_once_and_durable(method, hours, side, recorder):
    end = ENTRY + hours*HOUR
    recorder.observe(method, watch('pending', side), {}, DECISION)
    recorder.observe(method, watch(side=side), quotes(ENTRY), ENTRY)
    restart = ForwardWatch(recorder.storage, None)
    restart.observe(method, watch(side=side), quotes(ENTRY+1, 200.), ENTRY+1)
    assert restart.summary()[method]['hours'] == 1
    assert restart.summary()[method]['active'] == 1
    for at, q in [(end-1, quotes(end-1)), (end, quotes(end-1)),
                  (end, quotes(end, exchange_time_ms=end-1)), (end, quotes(end, base='BTC')),
                  (end, quotes(end, venue='hyperliquid')), (end+1,{})]:
        restart.settle(q, at)
        assert restart.summary()[method]['active'] == 1
    restart.settle(quotes(end+61000,110.), end+61000)
    restart.settle(quotes(end+62000,125.), end+62000)
    s = restart.summary()[method]
    assert (s['signals'],s['closed'],s['active'],s['late']) == (1,1,0,1)
    entry, exit_, sign = (100.01,110.,1) if side=='long' else (100.,110.01,-1)
    assert s['net'] == pytest.approx(40/entry * ((exit_-entry)*sign - .00075*(entry+exit_)))
    assert s['wins'] == int(sign > 0)
    assert s['recent'][0]['due_ms'] == end
    assert not recorder.storage.query("SELECT name FROM sqlite_master WHERE name LIKE 'manual_paper_%'")


@pytest.mark.parametrize('state', ['quiet','cooldown','market','history'])
def test_rejected_setups_are_never_booked(state, recorder):
    recorder.observe('market72', watch(state), quotes(ENTRY), ENTRY)
    assert recorder.summary()['market72']['signals'] == 0


def test_missed_setup_cannot_be_filled_later(recorder):
    for state, t in [('spread', ENTRY), ('no_quote', ENTRY+1), ('expired', ENTRY+QUARTER)]:
        recorder.observe('relative', watch(state), quotes(t), t)
        recorder.settle({}, t)
    s = recorder.summary()['relative']
    assert (s['hours'],s['missed'],s['closed'],s['active']) == (1,1,0,0)
    assert not recorder.summary()['market72']['hours']


@pytest.mark.asyncio
async def test_sampling_without_dashboard(recorder, monkeypatch):
    from src.service import forward_watch
    monkeypatch.setattr(forward_watch, 'now_ms', lambda: ENTRY)
    monkeypatch.setattr(forward_watch, 'relative_watch', lambda *args, **kw: watch())
    recorder.market = NS(relative_feed=object(), paper_markets=NS(quotes=quotes))
    await recorder.sample()
    await recorder.sample()
    assert [s['active'] for s in recorder.summary().values()] == [1,1]


@pytest.mark.asyncio
@pytest.mark.parametrize("side,sign", [('long',-1),('short',1)])
async def test_provisional_then_final_net_at_publication(side, sign, monkeypatch, recorder):
    from src.service import forward_funding, forward_watch
    recorder.observe('market72', watch(side=side), quotes(ENTRY), ENTRY)
    end = ENTRY+72*HOUR
    recorder.settle(quotes(end, 100.), end)
    clock = [end]
    monkeypatch.setattr(forward_watch, 'now_ms', lambda: clock[0])
    calls = []

    async def history(base, start, stop, now):
        assert base == 'ETH' and start == ENTRY and stop == end
        calls.append(now)
        if len(calls) == 1:
            raise ValueError('publication pending')
        return [(ENTRY+i*8*HOUR, .001, 100.) for i in range(1,10)]

    monkeypatch.setattr(forward_funding, 'fetch_funding', history)
    with pytest.raises(ValueError):
        await recorder.reconcile()
    before = recorder.summary()['market72']
    assert before['net_funded'] is None and before['settled'] == 0
    await recorder.reconcile()
    assert len(calls) == 1
    clock[0] += 8*HOUR
    await recorder.reconcile()
    await recorder.reconcile()
    after = recorder.summary()['market72']
    assert len(calls) == 2 and after['settled'] == 1
    assert after['wins_funded'] == int(side == 'short')
    expected = sign * 40/(100.01 if side=='long' else 100.) * .9
    assert after['net_funded'] == pytest.approx(before['net']+expected)
    assert after['recent'][0]['funding'] == pytest.approx(expected)

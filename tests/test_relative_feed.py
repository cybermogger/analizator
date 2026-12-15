import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.providers.common import metadata
from src.providers.instruments import InstrumentRegistry
from src.providers.types import Instrument, MarketType, NormalizedCandle
from src.service.relative_feed import BASES, HOUR_MS, RelativeFeed


BOUNDARY = HOUR_MS * 490_000
NOW = BOUNDARY + 7_000


def contract(base):
    return Instrument(f"id:{base}", f"asset:{base}", "binance", "binance-usdm",
                      MarketType.PERPETUAL, base, "USDT", base + "USDT", 3, 5)


def candles(instrument, count=37):
    result = []
    for i in range(-count, 0):
        start = BOUNDARY + i * HOUR_MS
        end = start + HOUR_MS - 1
        meta = metadata(instrument, exchange_timestamp_ms=end, received_at_ms=NOW, source="fixture")
        result.append(NormalizedCandle(meta, "1h", start, end, 100, 103, 99, 101, 2))
    return result


class Market:
    def __init__(self, *instruments):
        self.instruments = InstrumentRegistry(instruments)
        self.providers = {"binance": self}
        self.provider_id = "binance"
        self._catalog_state = {"binance:perpetual": dict(status="fresh", received_at_ms=NOW - 100)}
        self._catalog_max_age_ms = 1_800_000
        self.calls = []
        self.responses = {item.base: candles(item) for item in instruments}
        self.in_gate = False

    async def _provider_request(self, provider_id, operation):
        assert provider_id == "binance"
        self.in_gate = True
        try:
            return await operation()
        finally:
            self.in_gate = False

    async def fetch_candles(self, instrument, interval, *, start_ms, limit):
        assert self.in_gate
        self.calls.append((instrument.base, interval, start_ms, limit))
        value = self.responses[instrument.base]
        if isinstance(value, BaseException):
            raise value
        return value


def test_exact_perpetual_whitelist_and_provider_availability():
    btc = contract("BTC")
    market = Market(btc, contract("FAKE"), replace(contract("SOL"), active=False),
                    replace(btc, instrument_id="spot", market_type=MarketType.SPOT),
                    replace(btc, instrument_id="quarterly", venue_symbol="BTCUSDT_261225"),
                    replace(contract("ETH"), venue="binance-spot"),
                    replace(contract("ADA"), quote="USDC"),
                    replace(contract("LTC"), provider="other"))
    feed = RelativeFeed(market, clock=lambda: NOW)
    assert feed.contracts() == {"BTC": "id:BTC"}
    state = market._catalog_state["binance:perpetual"]
    state["received_at_ms"] = NOW - 1_800_001
    assert not feed.contracts()
    state.update(status="stale", received_at_ms=NOW)
    assert not feed.contracts()
    state.update(status="fresh")
    market.providers.clear()
    assert not feed.contracts()


async def test_limit_no_open_candle_no_lookahead_and_no_stale_or_delisted_bars():
    btc = contract("BTC")
    market = Market(btc)
    rows = candles(btc, 499)
    end = BOUNDARY + HOUR_MS - 1
    rows.append(replace(rows[-1], metadata=replace(rows[-1].metadata, exchange_timestamp_ms=end),
                        open_time_ms=BOUNDARY, close_time_ms=end, closed=False))
    market.responses["BTC"] = rows
    feed = RelativeFeed(market, clock=lambda: NOW)
    await feed.refresh()
    assert market.calls == [("BTC", "1h", BOUNDARY - 499 * HOUR_MS, 499)]
    assert feed.histories(NOW) == {"BTC": rows[:-1]}
    feed.histories(NOW)["BTC"].clear()
    assert len(feed.histories(NOW)["BTC"]) == 499
    assert not feed.histories(NOW - 1)
    assert not feed.histories(BOUNDARY + HOUR_MS)
    market.instruments.upsert(replace(btc, active=False))
    assert not feed.histories(NOW)


@pytest.mark.parametrize("bad", [
    lambda r: r[2:], lambda r: r[:-1], lambda r: r[:10] + r[11:],
    lambda r: r[:4] + r[3:], lambda r: r[::-1],
    lambda r: [replace(r[0], closed=False)] + r[1:],
    lambda r: [replace(r[0], interval="15m")] + r[1:],
    lambda r: [replace(r[0], open_time_ms=r[0].open_time_ms + 1)] + r[1:],
    *[lambda r, d=d: [replace(r[0], metadata=replace(r[0].metadata, **d))] + r[1:]
      for d in (dict(provider="other"), dict(venue="binance-spot"), dict(instrument_id="bad"),
                dict(exchange_time_kind="RECEIVE_TIME_FALLBACK"), dict(exchange_timestamp_ms=NOW),
                dict(received_at_ms=NOW + 1), dict(received_at_ms=BOUNDARY - 1))],
])
async def test_reject_bad_history(bad):
    market = Market(contract("BTC"))
    market.responses["BTC"] = bad(candles(contract("BTC"), 38))
    feed = RelativeFeed(market, clock=lambda: NOW)
    await feed.refresh()
    assert feed.histories(NOW) == {}


async def test_hour_rolls_during_request_discard_old_snapshot():
    market = Market(contract("BTC"), contract("SOL"))
    current = NOW
    request = market._provider_request

    async def delayed(*args):
        nonlocal current
        rows = await request(*args)
        current = BOUNDARY + HOUR_MS
        market._catalog_state["binance:perpetual"]["received_at_ms"] = current
        return rows

    market._provider_request = delayed
    feed = RelativeFeed(market, clock=lambda: current)
    await feed.refresh()
    assert len(market.calls) == 1
    assert not feed.histories(NOW)
    assert not feed.histories(current)


async def test_only_failed_contract_is_retried_and_cancellation_propagates():
    market = Market(contract("BTC"), contract("ETH"))
    market.responses["BTC"] = TimeoutError()
    feed = RelativeFeed(market, clock=lambda: NOW)
    await feed.refresh()
    assert set(feed.histories(NOW)) == {"ETH"}
    market.responses["BTC"] = candles(contract("BTC"))
    await feed.refresh()
    assert set(feed.histories(NOW)) == {"BTC", "ETH"}
    assert [call[0] for call in market.calls] == ["BTC", "ETH", "BTC"]
    market.responses["BTC"] = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await RelativeFeed(market, clock=lambda: NOW).run_forever()


async def test_retries_are_bounded_and_success_sleeps_until_new_close(monkeypatch):
    market = Market(*(contract(base) for base in BASES))
    market.responses["BTC"] = []
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 8:
            market.responses["BTC"] = candles(contract("BTC"))
        elif len(waits) == 9:
            raise asyncio.CancelledError

    monkeypatch.setattr("src.service.relative_feed.asyncio", SimpleNamespace(
        sleep=sleep, timeout=asyncio.timeout, CancelledError=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await RelativeFeed(market, clock=lambda: NOW).run_forever()
    assert waits == [5, 10, 20, 40, 80, 160, 300, 300, 3595]
    assert len(market.calls) == 12 + 8

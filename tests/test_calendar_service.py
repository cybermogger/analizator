import asyncio
from types import SimpleNamespace

import aiohttp
import pandas as pd
import pytest

from src.alerts.commands import TelegramCommandService
from src.service.calendar_feed import (
    BINANCE, DAY, HOUR, HYPERLIQUID, STEP, CalendarFeed, Market, _bars,
)
from src.service.calendar_strategy import CalendarStrategy
from tests.test_calendar_now import market


def ms(date):
    return int(pd.Timestamp(date, tz='UTC').value // 1_000_000)


def test_open_only_at_final_stamp_and_no_missing_or_duplicate_bars():
    first = [0, "20", "22", "19", None, None, STEP - 1]
    last = [STEP, "21", "9999", "0", None, None, 2 * STEP - 1]
    assert _bars([first, last], 0, STEP, STEP).tolist() == [[20, 22, 19], [21, 21, 21]]
    for bad in ([first], [last], [first, first], [first, [STEP, "0", "0", "0", None, None, 2 * STEP - 1]]):
        with pytest.raises(ValueError):
            _bars(bad, 0, STEP, STEP)


@pytest.mark.asyncio
async def test_binance_paging_uses_published_rates_and_reuses_history(monkeypatch):
    end = ms("2024-01-15 08:00")
    feed = CalendarFeed()
    calls = []

    async def get(session, path, **params):
        step = DAY if params.get("interval") == "1d" else STEP
        start = params["startTime"]
        if path == "fundingRate":
            calls.append((params["symbol"], start))
            return [dict(symbol=params["symbol"], fundingRate=".00002", fundingTime=t+4)
                    for t in range(start, min(start + 500 * STEP, params["endTime"] + 1), STEP)]
        assert path == "klines"
        return [[t, "42", "43", "40", 0, 0, t + step - 1]
                for t in range(start, params["endTime"] + 1, step)]

    monkeypatch.setattr(feed, "_get", get)
    data = await feed.load(end+5000)
    assert data.venue == BINANCE and len(calls) == 4
    assert data.high.shape == (len(data.opens)-1, 2)
    assert data.daily.index[-1] == data.opens.index[-1].normalize()
    assert data.last_funding_ms == end+4
    assert data.funding.iloc[-1, 1] == pytest.approx(.00002)
    await feed.load(end+STEP+5000)
    assert calls[-2:] == [("BTCUSDT", end+STEP), ("ETHUSDT", end+STEP)]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["future", "gap", "duplicate", "asset", "nan", "empty"])
async def test_unconfirmed_funding_blocks_publication(monkeypatch, kind):
    feed = CalendarFeed()
    rows = [dict(symbol="BTCUSDT", fundingRate=.001, fundingTime=t+2) for t in (0, STEP)]
    if kind == "asset":
        rows[0]["symbol"] = "ETHUSDT"
    elif kind == "nan":
        rows[1]["fundingRate"] = "nan"
    elif kind == "empty":
        rows.clear()
    else:
        rows[1]["fundingTime"] = {"future": STEP+51, "gap": 2*STEP, "duplicate": 2}[kind]

    async def get(*args, **kwargs):
        return rows
    monkeypatch.setattr(feed, "_get", get)
    with pytest.raises(ValueError):
        await feed._funding(None, BINANCE, "BTCUSDT", 0, STEP, STEP+50)
    assert not feed._rates[(BINANCE, "BTCUSDT")]


@pytest.mark.asyncio
async def test_auto_fallback_rebuilds_both_contracts_on_one_venue(monkeypatch):
    feed = CalendarFeed("auto")
    calls = []

    async def get(session, path, **params):
        calls.append(params["symbol"])
        raise aiohttp.ClientResponseError(None, (), status=451)

    async def info(session, payload):
        if payload["type"] == "fundingHistory":
            return [dict(coin=payload["coin"], fundingRate=.0001, time=t+2)
                    for t in range(payload["startTime"], payload["endTime"]+1, HOUR)]
        req = payload["req"]
        return [dict(t=t, T=t+4*HOUR-1, s=req["coin"], i="4h", o=100.,
                     h=105. if t % STEP else 102., l=95. if t % STEP else 98.)
                for t in range(req["startTime"], req["endTime"]+1, 4*HOUR)]

    monkeypatch.setattr(feed, "_get", get)
    monkeypatch.setattr(feed, "_info", info)
    cutoff = ms("2024-01-07 08:00") + 5000
    data = await feed.load(cutoff)
    assert data.venue == HYPERLIQUID
    assert (data.high == 105).all() and (data.low == 95).all()
    assert data.funding.iloc[-1, 0] == pytest.approx(.0008)
    await feed.load(cutoff+STEP)
    assert calls == ["BTCUSDT"]


@pytest.mark.asyncio
async def test_paper_service_concurrent_refresh_expiry_month_and_telegram():
    grid = ms("2024-01-31 16:00")
    clock = [grid + 1000]
    calls = []

    async def load(cutoff):
        calls.append(cutoff)
        if len(calls) == 2:
            raise OSError("no feed")
        end = pd.Timestamp(cutoff // STEP * STEP, unit="ms", tz="UTC")
        daily, prices, rates, hi, lo = market(end.strftime("%Y-%m-%d %H:%M"))
        return Market(BINANCE, daily, prices, rates, hi, lo, cutoff-500, cutoff)

    feed = SimpleNamespace(venue=BINANCE, load=load)
    service = CalendarStrategy(feed=feed, clock=lambda: clock[0])
    chat = TelegramCommandService(SimpleNamespace(calendar_strategy=service, telegram=None, repository=None))
    assert service.snapshot()["status"] == "loading"
    await asyncio.gather(service.refresh(), service.refresh())
    state = service.snapshot()
    assert len(calls) == 1 and state["status"] == "ready"
    assert state["next_rebalance_ms"] == state["next_settlement_ms"] == grid + STEP
    assert state["primary"] == "balanced"
    assert set(state["portfolios"]) == {"balanced", "dual", "cautious", "adaptive"}
    assert state["history"]["months"] == 35
    assert state["history"]["cautious"]["losses"] == 5
    assert state["history"]["adaptive"]["losses"] == 5
    assert "USDT" in (await chat.handle("/status"))[0]
    clock[0] += STEP
    assert not service.snapshot()["portfolios"] and service.snapshot()["status"] == "stale"
    assert "USDT" not in (await chat.handle("/signals"))[0]
    await service.refresh()
    assert service.snapshot()["status"] == "error"
    await service.refresh()
    state = service.snapshot()
    assert state["month"] == "2024-02" and state["portfolios"]["balanced"]["equity"] == 1000
    assert state["next_rebalance_ms"] == ms("2024-02-05")


@pytest.mark.asyncio
@pytest.mark.parametrize("venue,suffix", [(BINANCE, "USDT"), (HYPERLIQUID, "")])
async def test_calendar_signals_use_the_same_symbols_as_positions(venue, suffix):
    grid = ms("2024-01-31 16:00")

    async def load(cutoff):
        return Market(venue, *market("2024-01-31 16:00"), cutoff - 500, cutoff)

    service = CalendarStrategy(feed=SimpleNamespace(venue=venue, load=load), clock=lambda: grid + 1000)
    await service.refresh()
    state = service.snapshot()
    assert state["status"] == "ready"
    for book in state["portfolios"].values():
        symbols = {row["symbol"] for row in book["positions"]}
        assert symbols == {"BTC" + suffix, "ETH" + suffix}
        assert book["signals"]
        assert all(row["symbol"] in symbols and row["at_ms"] <= grid for row in book["signals"])

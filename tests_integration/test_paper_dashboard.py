"""Only local simulated fills; exercise real HTTP routes with temporary storage."""
from types import SimpleNamespace as NS
from copy import deepcopy
import time

from aiohttp.test_utils import TestClient, TestServer
import pytest

from src.dashboard.server import create_dashboard_app
from src.data.storage import SQLiteStorage
from src.paper.manual import ManualPaper
from src.providers.instruments import InstrumentRegistry
from src.providers.types import Instrument, MarketType
from src.service.calendar_feed import BINANCE
from src.service.portfolio_quotes import PaperMarkets, fresh_quote, live_marks


def fixture_service(storage):
    instruments = InstrumentRegistry()
    prices = {}
    for symbol, bid, ask in [("BTC", 100., 102.), ("ETH", 40., 42.), ("SOL", 8., 9.)]:
        iid = symbol + "-perp"
        instruments.register(Instrument(iid, symbol, "binance", "binance-usdm", MarketType.PERPETUAL,
                                        symbol, "USDT", symbol + "USDT", 2, 4))
        now = int(time.time()*1000)
        meta = NS(instrument_id=iid, provider="binance", venue="binance-usdm",
                  exchange_time_kind="EXCHANGE_EVENT", received_at_ms=now, exchange_timestamp_ms=now-20)
        prices[iid] = NS(metadata=meta, bid=bid, ask=ask)
    market = NS(instruments=instruments, truth_engine=NS(latest_bbo=prices.get),
                membership=[NS(instrument_id="SOL-perp")])
    state = {"status": "ready", "venue": BINANCE, "capital": 1000.,
             "portfolios": {"balanced": {"balance": 950., "equity": 950., "positions": [
                 {"symbol": "BTCUSDT", "units": -.5, "entry_price": 99.},
                 {"symbol": "ETHUSDT", "units": 2., "entry_price": 40.}]}}}
    calendar = NS(snapshot=lambda: state, feed=NS(venue=BINANCE))
    market.paper_markets = PaperMarkets(market, ManualPaper(storage), calendar)
    return NS(market_data=market, calendar_strategy=calendar), prices


@pytest.fixture
def storage(tmp_path):
    db = SQLiteStorage(tmp_path / "demo.sqlite")
    yield db
    db.close()


def test_mark_uses_same_venue_and_leaves_settlement_immutable(storage):
    service, prices = fixture_service(storage)
    state = service.calendar_strategy.snapshot()
    original = deepcopy(state)
    now = int(time.time()*1000)
    current = live_marks(state, service.market_data, now)["live"]["portfolios"]["balanced"]
    assert current["equity"] == 951 and current["net"] == -49
    assert [p["unrealized"] for p in current["positions"]] == [-1, 2]
    assert current["leverage"] == pytest.approx((.5 * 101 + 2 * 41) / 951)
    assert current["leverage"] == pytest.approx(sum(p["exposure_x"] for p in current["positions"]))
    assert state == original
    prices["BTC-perp"].metadata.venue = "binance-spot"
    assert "live" not in live_marks(state, service.market_data, now)


@pytest.mark.parametrize("field,value", [("exchange_timestamp_ms", -31_000),
                                          ("received_at_ms", -31_000), ("received_at_ms", 1000)])
def test_stale_and_future_book_rejected(storage, field, value):
    service, prices = fixture_service(storage)
    now = int(time.time()*1000)
    setattr(prices["BTC-perp"].metadata, field, now + value)
    assert fresh_quote(service.market_data, "BTC-perp", now) is None


@pytest.mark.asyncio
async def test_manual_roundtrip_separate_from_strategy_and_quotes_verified(storage):
    service, prices = fixture_service(storage)
    market = service.market_data
    async with TestClient(TestServer(create_dashboard_app(service))) as client:
        for path in ["/paper.js", "/paper.css", "/api/paper"]:
            resp = await client.get(path)
            assert resp.status == 200 and resp.headers["Cache-Control"] == "no-store"
        before = await (await client.get("/api/strategy")).json()
        headers = {"Origin": str(client.make_url("/")).rstrip("/"), "X-Paper-Trade": "1"}
        order = dict(action="open", instrument_id="SOL-perp", margin=100., side="short",
                     leverage=2, request_id="first")
        url = "/api/paper"
        assert (await client.post(url, json=order)).status == 403
        assert (await client.post(url, json=order, headers={**headers, "Origin": "https://example.org"})).status == 403
        assert (await client.post(url, json={**order, "price": 0.1}, headers=headers)).status == 400
        assert (await client.post(url, json={**order, "instrument_id": "FAKE"}, headers=headers)).status == 400
        response = await client.post(url, json=order, headers=headers)
        assert response.status == 200
        result = await response.json()
        position, = result["positions"]
        assert position["entry_price"] == 8 and position["price"] == 9
        assert position["unrealized"] == -25
        assert result["balance"] == pytest.approx(999.90)
        market.membership = []
        assert "SOL-perp" in market.paper_markets.pinned_ids()
        prices["SOL-perp"].metadata.received_at_ms -= 31_000
        close = dict(action="close", position_id=position["position_id"], request_id="second")
        assert (await client.post(url, json=close, headers=headers)).status == 400
        assert (await (await client.get(url)).json())["equity"] is None
        prices["SOL-perp"].metadata.received_at_ms += 31_000
        prices["SOL-perp"].bid, prices["SOL-perp"].ask = 5., 6.
        result = await (await client.post(url, json=close, headers=headers)).json()
        assert result["balance"] == pytest.approx(1049.825)
        assert len(result["history"]) == 1 and not result["positions"]
        assert "SOL-perp" not in market.paper_markets.pinned_ids()
        assert await (await client.get("/api/strategy")).json() == before


def test_background_mark_closes_isolated_position_even_without_dashboard(storage):
    service, prices = fixture_service(storage)
    desk = service.market_data.paper_markets
    now = int(time.time()*1000)
    desk.view(now, dict(action="open", instrument_id="SOL-perp", margin=100., side="short",
                        leverage=2, request_id="short"))
    prices["SOL-perp"].ask = 13.
    desk.mark(now)
    assert desk.ledger.open_instrument_ids() == []
    assert desk.view(now)["history"][0]["reason"] == "liquidation"


@pytest.mark.asyncio
async def test_ranked_paper_signal_rechecked_and_closed_without_browser(storage):
    service, prices = fixture_service(storage)
    frames = ("15m", "1h", "4h")
    def card(symbol, trends):
        return dict(instrument_id=symbol+"-perp", base=symbol, quote="USDT", venue="binance-usdm",
                    market_type="perpetual", observed_at_ms=int(time.time()*1000), observation_status="OBSERVED",
                    candles={tf: {"trend": trend} for tf, trend in zip(frames, trends)},
                    candle_quality={tf: {"status": "FRESH"} for tf in frames})
    rows = [card("BTC", ["UP", "UP", "DOWN"]), card("SOL", ["DOWN"]*3), card("ETH", ["UP"]*3)]
    service.market_analysis = NS(markets=lambda n: rows)
    url = "/api/paper?signals=1"
    async with TestClient(TestServer(create_dashboard_app(service))) as client:
        headers = {"Origin": str(client.make_url("/")).rstrip("/"), "X-Paper-Trade": "1"}
        async def ranking():
            return (await (await client.get(url)).json())["ranked"]
        assert [r["instrument_id"] for r in await ranking()] == ["ETH-perp", "SOL-perp", "BTC-perp"]
        rows[2]["observed_at_ms"] -= 180_001
        rows[0]["candle_quality"]["4h"]["status"] = "STALE"
        signal, = await ranking()
        assert signal["side"] == "short" and signal["votes"] == 3
        order = dict(action="open", instrument_id="SOL-perp", side="short", margin=100, leverage=2,
                     request_id="demo", take_profit=7, stop_loss=10)
        rows[1]["venue"] = "other"
        assert not await ranking()
        assert (await client.post(url, json=order, headers=headers)).status == 400
        rows[1]["venue"] = "binance-usdm"
        assert (await client.post(url, json=order, headers=headers)).status == 200
        prices["SOL-perp"].bid, prices["SOL-perp"].ask = 5., 6.
        service.market_data.paper_markets.mark(int(time.time()*1000))
        result = await (await client.get(url)).json()
        assert result["history"][0]["reason"] == "take_profit"
        assert result["history"][0]["entry_source"] == "trend"
        assert not result["positions"]


async def test_relative_window_rechecked_no_fallback_to_trend_and_source_persisted(storage, monkeypatch):
    from src.dashboard import server
    from src.dashboard.relative import HOUR, QUARTER

    service, prices = fixture_service(storage)
    boundary = HOUR * 500000
    now = boundary + QUARTER + 3000
    monkeypatch.setattr(server, "time", NS(time=lambda: now / 1000))
    for book in prices.values():
        book.metadata.received_at_ms = now
        book.metadata.exchange_timestamp_ms = now - 1
    prices["SOL-perp"].bid, prices["SOL-perp"].ask = 8.5, 8.501
    prices["SOL-perp"].metadata.exchange_time_kind = "EXCHANGE_EVENT"
    candles = {base: [NS(interval="1h", closed=True, open_time_ms=boundary - (37-i)*HOUR,
                         close=100 if base == "BTC" else (104 if i == 36 else 100 + i%2*.1),
                         volume=20 if i==36 else 10) for i in range(37)] for base in ["BTC", "SOL"]}
    service.market_data.relative_feed = NS(contracts=lambda: {"SOL":"SOL-perp", "BTC":"BTC-perp"},
                                           histories=lambda _: candles)
    service.market_analysis = NS(markets=lambda _: [])
    url = "/api/paper?signals=1&mode=relative&decision="
    async with TestClient(TestServer(create_dashboard_app(service))) as client:
        headers = {"Origin": str(client.make_url("/")).rstrip("/"), "X-Paper-Trade": "1"}
        state = await (await client.get(url)).json()
        assert state["relative"]["rows"][0]["state"] == "ready" and not state["ranked"]
        order = dict(action="open", instrument_id="SOL-perp", side="short", margin=83.33, leverage=1,
                     request_id="relative")
        assert (await client.post(url+str(boundary-HOUR), json=order, headers=headers)).status == 400
        url += str(boundary)
        assert state["market72"]["status"] == "loading"
        assert (await client.post(url.replace("mode=relative", "mode=market72"),
                                  json=order, headers=headers)).status == 400
        assert (await client.post(url, json=dict(order, side="long"), headers=headers)).status == 400
        prices["SOL-perp"].ask = 8.6
        assert (await client.post(url, json=order, headers=headers)).status == 400
        prices["SOL-perp"].ask = 8.501
        result = await (await client.post(url, json=order, headers=headers)).json()
        position, = result["positions"]
        assert position["entry_source"] == "relative_v1"
        assert ManualPaper(storage).open_instrument_ids() == ["SOL-perp"]
        close = dict(action="close", position_id=position["position_id"], request_id="exit")
        result = await (await client.post("/api/paper", json=close, headers=headers)).json()
        assert result["history"][0]["entry_source"] == "relative_v1"
        duplicate = await client.post(url, json=dict(order, request_id="second"), headers=headers)
        assert duplicate.status == 400
        assert "уже была" in (await duplicate.json())["error"]
        assert not service.market_data.paper_markets.ledger.open_instrument_ids()

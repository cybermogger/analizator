from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer
import pytest

from src.dashboard import server


NOW = 1_800_000_012_345
OPEN = 1_800_000_000_000 - 300_000
IID = "binance:perpetual:BTC-USDT"


class CalendarService:
    @property
    def strategy_shadow(self):
        raise AssertionError("calendar mode must not read old paper plans")

    @property
    def market_forecasts(self):
        raise AssertionError("calendar mode must not run the old model")


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(server, "time", SimpleNamespace(time=lambda: NOW / 1000))
    svc = CalendarService()
    svc.state = {"status": "WAITING", "primary": "balanced", "portfolios": {}, "history": {}}
    svc.calendar_strategy = SimpleNamespace(snapshot=lambda: svc.state)
    svc.events = svc.onchain = SimpleNamespace(latest=lambda limit: [])
    svc.card = {
        "instrument_id": IID, "base": "BTC", "quote": "USDT", "market_type": "perpetual",
        "provider": "binance", "venue": "binance-usdm", "internal_note": "not public",
        "candle_quality": {"5m": {"status": "FRESH_WITH_GAPS"}},
        "bbo": {"bid": 101., "ask": 102., "received_at_ms": NOW - 1, "spread_bps": 98.,
                "source_provider": "binance", "source_venue": "binance-usdm"},
    }
    svc.bars = []
    for offset in range(-39, 2):
        opening = OPEN + offset * 300_000
        svc.bars.append(SimpleNamespace(
            interval="5m", open_time_ms=opening, close_time_ms=opening + 299_999,
            close=100. + offset, closed=True,
            metadata=SimpleNamespace(instrument_id=IID, received_at_ms=NOW - 1)))

    def history(instrument_id, interval):
        assert (instrument_id, interval) == (IID, "5m")
        return svc.bars

    svc.market_analysis = SimpleNamespace(markets=lambda limit: [svc.card], candle_history=history)
    return svc


@pytest.mark.asyncio
async def test_calendar_api_has_one_strategy_source(service):
    async with TestClient(TestServer(server.create_dashboard_app(service))) as client:
        for status in ("WAITING", "READY"):
            service.state["status"] = status
            response = await client.get("/api/strategy")
            assert response.status == 200 and response.headers["Cache-Control"] == "no-store"
            assert await response.json() == service.state
        for path in ("/api/best", "/api/forecasts?horizon=2h", "/api/signal-audit"):
            response = await client.get(path)
            assert response.status == 410 and response.headers["Cache-Control"] == "no-store"
            assert (await response.json())["replacement"] == "/api/strategy"
        response = await client.get("/api/snapshot")
        assert response.status == 200
        body = await response.json()
        assert body["strategy_id"] == "btc-eth-calendar-v1" and body["primary"] == "balanced"
        assert body["signals"] == body["paper_journal"] == body["forecast_horizons"] == []
        assert body["forecast_performance"] is None
        assert "not public" not in str(body)
        assert body["forecasts"] == [{
            "instrument_id": IID, "base": "BTC", "quote": "USDT", "market_type": "perpetual",
            "venue": "binance-usdm", "sparkline": list(range(65, 101)),
            "signal_anchor_ms": OPEN, "source_close": 100., "reference_mid": 101.5,
        }]


def test_chart_never_bridges_missing_bars(service):
    del service.bars[-5]
    quote = server.snapshot(service)["forecasts"][0]
    assert quote["sparkline"] == [98., 99., 100.]
    assert quote["signal_anchor_ms"] == OPEN


@pytest.mark.parametrize("invalid", ["open", "future", "nonfinite", "wrong_market", "stale", "late"])
def test_chart_withholds_invalid_or_stale_prices(service, invalid):
    last = service.bars[-2]
    if invalid == "open":
        last.closed = False
    elif invalid == "future":
        last.metadata.received_at_ms = NOW + 1
    elif invalid == "nonfinite":
        last.close = float("nan")
    elif invalid == "wrong_market":
        last.metadata.instrument_id = "other"
    elif invalid == "stale":
        service.card["candle_quality"]["5m"]["status"] = "STALE"
    elif invalid == "late":
        del service.bars[-2]
    service.card["bbo"]["received_at_ms"] = NOW - 30_001
    body = server.snapshot(service)
    quote = body["forecasts"][0]
    assert quote["sparkline"] == []
    assert quote["signal_anchor_ms"] is quote["source_close"] is quote["reference_mid"] is None
    assert body["markets"][0]["price"] is None


@pytest.mark.asyncio
async def test_legacy_dashboard_keeps_original_api():
    legacy = SimpleNamespace(market_forecasts=None)
    async with TestClient(TestServer(server.create_dashboard_app(legacy))) as client:
        assert (await client.get("/api/strategy")).status == 404
        forecasts = await client.get("/api/forecasts?horizon=1h")
        assert await forecasts.json() == {"forecasts": [], "horizon": "1h"}
        best = await client.get("/api/best")
        assert (await best.json())["leader"] is None

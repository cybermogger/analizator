"""Default daemon must serve the calendar model without starting legacy signal engines."""

import asyncio
from unittest.mock import AsyncMock

from aiohttp.test_utils import TestClient, TestServer
import pytest

from src.dashboard.server import create_dashboard_app
from src.service.analyzer import AnalyzerService
from src.service.config import load_config
from src.service.scheduler import run_daemon


@pytest.mark.asyncio
async def test_default_daemon_starts_calendar_only(tmp_path, monkeypatch):
    cfg, _ = load_config("config.yaml")
    cfg["dashboard"]["enabled"] = False  # TestServer binds an ephemeral local port instead.
    cfg["alerts"]["enabled"] = False
    for setting in ("sqlite_path", "logs_path", "models_path", "raw_path"):
        cfg["storage"][setting] = str(tmp_path / setting)
    service = AnalyzerService(cfg)
    assert service.calendar_strategy is not None
    assert service.market_forecasts is None and service.strategy_shadow is None
    assert getattr(service.market_analysis, "forecasts", None) is None

    for worker in (service.market_analysis, service.events, service.onchain,
                   service.market_data, service.websocket, service.telegram_commands):
        monkeypatch.setattr(worker, "run_forever", AsyncMock())
    old_cycle = AsyncMock()
    monkeypatch.setattr(service, "analysis_cycle", old_cycle)
    started = asyncio.Event()

    async def unavailable(cutoff):
        started.set()
        raise OSError("offline test")

    monkeypatch.setattr(service.calendar_strategy.feed, "load", unavailable)
    task = asyncio.create_task(run_daemon(service))
    try:
        await asyncio.wait_for(started.wait(), timeout=4)
        async with TestClient(TestServer(create_dashboard_app(service))) as client:
            response = await client.get("/api/strategy")
            state = await response.json()
            assert state["primary"] == "balanced" and state["history"]["months"] == 35
            assert state["status"] == "error" and not state["portfolios"]
            assert (await client.get("/api/best")).status == 410
            assert (await client.get("/api/signal-audit")).status == 410
            old_cycle.assert_not_awaited()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

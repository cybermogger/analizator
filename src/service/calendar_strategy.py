"""Continuously mark the current BTC/ETH paper month on an eight-hour UTC grid."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json

import aiohttp
import structlog

from src.research.calendar_now import calculate
from src.research.calendar_report import load_history
from .calendar_feed import BINANCE, HYPERLIQUID, STEP, CalendarFeed, utc_ms


def _next_review(stamp):
    """The next Monday decision or the earlier monthly reset."""
    midnight = stamp.replace(hour=0, minute=0, second=0, microsecond=0)
    monday = midnight + timedelta(days=7 - midnight.weekday())
    reset = (midnight.replace(day=28) + timedelta(days=4)).replace(day=1)
    return int(min(monday, reset).timestamp() * 1000)


class CalendarStrategy:
    def __init__(self, source="binance", *, feed=None, clock=utc_ms):
        self.feed = feed or CalendarFeed(source)
        self.clock = clock
        self._lock = asyncio.Lock()
        self._result = None
        self._checked = None
        self._problem = None
        self.log = structlog.get_logger("calendar_strategy")
        try:
            self.history = load_history()
        except ValueError:
            self.log.warning("calendar_history_invalid")
            self.history = None

    def snapshot(self):
        now = self.clock()
        grid = now // STEP * STEP
        stamp = datetime.fromtimestamp(grid / 1000, timezone.utc)
        common = dict(strategy_id="btc-eth-calendar-v1", primary="balanced",
                      mode="paper_reconstruction", capital=1000, month=stamp.strftime("%Y-%m"),
                      checked_at_ms=self._checked, next_rebalance_ms=_next_review(stamp),
                      next_settlement_ms=grid+STEP, history=self.history)
        if self._result is not None and self._result['as_of_ms'] == grid and now >= self._checked:
            return {**common, **self._result}
        if self._problem:
            status, message = self._problem
        elif self._result:
            status, message = "stale", "Ждём подтверждения нового среза. Предыдущие позиции скрыты."
        else:
            status, message = "loading", "Загружаем историю BTC и ETH, проверяем ставки финансирования."
        venue = self.feed.venue
        return {**common, "status": status, "message": message, "as_of_ms": None,
                "venue": venue, "currency": "USDC" if venue == HYPERLIQUID else "USDT",
                "portfolios": {}}

    async def refresh(self):
        async with self._lock:
            cutoff = self.clock()
            grid = cutoff // STEP * STEP
            if self.snapshot()["status"] == "ready":
                return
            try:
                market = await self.feed.load(cutoff)
                if (market.venue not in (BINANCE, HYPERLIQUID)
                        or market.opens.index[-1].value // 1_000_000 != grid
                        or not grid <= market.last_funding_ms <= cutoff <= market.received_at_ms):
                    raise ValueError("Unconfirmed latest settlement")
                books = await asyncio.to_thread(calculate, market.daily, market.opens,
                                                market.funding, market.high, market.low)
                fallback = market.venue == HYPERLIQUID
                if fallback:
                    for book in books.values():
                        for row in book["positions"] + book["signals"]:
                            row["symbol"] = row["symbol"].removesuffix("USDT")
                result = dict(status="ready", as_of_ms=grid, received_at_ms=market.received_at_ms,
                              last_funding_ms=market.last_funding_ms,
                              venue=market.venue, currency="USDC" if fallback else "USDT",
                              portfolios=books,
                              message=("Расчёт на Hyperliquid. Часовые ставки суммируются за 8 часов. "
                                       "Исторический тест выполнен на другом рынке, Binance." if fallback else ""))
                json.dumps(result, allow_nan=False)
                checked = self.clock()
                if not market.received_at_ms <= checked < grid + STEP:
                    raise ValueError("Settlement changed during calculation")
                self._checked = checked
                self._result = result
                self._problem = None
            except Exception as exc:
                self._result = None
                self._checked = self.clock()
                if isinstance(exc, (ValueError, KeyError, IndexError, AssertionError)):
                    self._problem = ("stale", "Не подтверждены все свечи и ставки финансирования. Повторяем проверку.")
                elif isinstance(exc, (aiohttp.ClientError, OSError, TimeoutError)):
                    self._problem = ("error", "Биржа временно недоступна. Повторяем подключение.")
                else:
                    self._problem = ("error", "Ошибка расчёта. Позиции скрыты до следующей проверки.")
                self.log.warning("calendar_refresh_failed", error_type=type(exc).__name__)

    async def run_forever(self):
        failures = 0
        while True:
            await self.refresh()
            state = self.snapshot()
            if state["status"] == "ready":
                failures = 0
                # Allow time for the funding print just after the UTC boundary.
                delay = (state["next_settlement_ms"] - self.clock()) / 1000 + 5
            else:
                delay = min(300, 15 * 2**min(failures, 5))
                failures += 1
            await asyncio.sleep(max(1, delay))

"""Hourly, memory-only Binance USD-M observations for the relative ranking."""
from __future__ import annotations

import asyncio

import structlog

from src.providers.common import now_ms
from src.providers.types import Instrument, MarketType, NormalizedCandle


BASES = ("BTC", "ETH", "BNB", "SOL", "XRP", "DOGE", "ADA", "LINK", "AVAX", "DOT", "SUI", "LTC")
HOUR_MS = 3_600_000
LIMIT = 499
MIN_BARS = 37


def _closed(rows, instrument: Instrument, start: int, now: int) -> tuple[NormalizedCandle, ...]:
    """Binance labels each bar with its inclusive final millisecond."""
    boundary = start // HOUR_MS * HOUR_MS
    if not start <= now < boundary + HOUR_MS:
        return ()
    bars = []
    for row in rows:
        if not isinstance(row, NormalizedCandle):
            return ()
        meta = row.metadata
        if (row.interval != "1h" or meta.provider != instrument.provider
                or meta.venue != instrument.venue or meta.instrument_id != instrument.instrument_id
                or meta.exchange_time_kind != "EXCHANGE_EVENT"
                or type(meta.received_at_ms) is not int or not start <= meta.received_at_ms <= now
                or type(row.open_time_ms) is not int or type(row.close_time_ms) is not int
                or type(meta.exchange_timestamp_ms) is not int
                or meta.exchange_timestamp_ms != row.close_time_ms
                or row.open_time_ms % HOUR_MS or row.close_time_ms != row.open_time_ms + HOUR_MS - 1):
            return ()
        if not row.closed and row.open_time_ms == boundary:
            continue
        if (row.closed is not True or row.close_time_ms >= boundary
                or (bars and row.open_time_ms != bars[-1].close_time_ms + 1)):
            return ()
        bars.append(row)
    if len(bars) < MIN_BARS or bars[-1].close_time_ms != boundary - 1:
        return ()
    return tuple(bars[-LIMIT:])


class RelativeFeed:
    """Keep one verified window per contract. Never substitute a different market."""

    def __init__(self, market, *, clock=now_ms):
        self.market = market
        self.clock = clock
        self._bars: dict[str, tuple[NormalizedCandle, ...]] = {}
        self.log = structlog.get_logger("relative_feed")

    def contracts(self) -> dict[str, str]:
        try:
            provider = self.market.providers.get("binance")
        except KeyError:
            return {}
        if provider is None or provider.provider_id != "binance":
            return {}
        # A configured seed instrument alone is not proof of an active market.
        catalog = getattr(self.market, "_catalog_state", None)
        if catalog is not None:
            state = catalog.get("binance:perpetual", {})
            received = state.get("received_at_ms")
            if (state.get("status") != "fresh" or type(received) is not int
                    or not 0 <= self.clock() - received <= self.market._catalog_max_age_ms):
                return {}
        result = {}
        for base in BASES:
            identity = ("binance", "binance-usdm", MarketType.PERPETUAL, base, "USDT", base + "USDT")
            try:
                # The registry enforces uniqueness of this full identity, including venue symbol.
                instrument = self.market.instruments.resolve_venue(*identity)
            except KeyError:
                continue
            if instrument.active and instrument.venue_identity == identity:
                result[base] = instrument.instrument_id
        return result

    def histories(self, now_ms: int) -> dict[str, list[NormalizedCandle]]:
        boundary = now_ms // HOUR_MS * HOUR_MS
        result = {}
        for base, instrument_id in self.contracts().items():
            bars = self._bars.get(instrument_id)
            if (bars and bars[-1].close_time_ms == boundary - 1
                    and all(row.metadata.received_at_ms <= now_ms for row in bars)):
                result[base] = list(bars)
        return result

    async def refresh(self) -> None:
        """Only retry gaps. One outstanding low-priority request leaves capacity for quotes."""
        now = self.clock()
        boundary = now // HOUR_MS * HOUR_MS
        active = self.contracts()
        self._bars = {key: bars for key, bars in self._bars.items()
                      if key in active.values() and bars[-1].close_time_ms == boundary - 1}
        for base, key in active.items():
            if key in self._bars:
                continue
            start = self.clock()
            if start // HOUR_MS * HOUR_MS != boundary:
                break
            try:
                if self.contracts().get(base) != key:
                    continue
                instrument = self.market.instruments.get(key)
                provider = self.market.providers.get("binance")
                async with asyncio.timeout(12):
                    rows = await self.market._provider_request(
                        "binance", lambda: provider.fetch_candles(
                            instrument, "1h", start_ms=boundary - LIMIT * HOUR_MS, limit=LIMIT
                        )
                    )
                bars = _closed(rows, instrument, start, self.clock())
                if bars and self.contracts().get(base) == key:
                    self._bars[key] = bars
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log.warning("relative_history_unavailable", base=base, error_type=type(exc).__name__)

    async def run_forever(self) -> None:
        retry = 5
        while True:
            try:
                await self.refresh()
                now = self.clock()
                complete = len(self.histories(now)) == len(BASES)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log.warning("relative_refresh_failed", error_type=type(exc).__name__)
                now, complete = self.clock(), False
            next_hour = (HOUR_MS - now % HOUR_MS) / 1000 + 2
            await asyncio.sleep(next_hour if complete else min(next_hour, retry))
            retry = 5 if complete or next_hour <= retry else min(300, retry * 2)

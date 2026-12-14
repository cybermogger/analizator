"""Public BTC/ETH market history for the calendar strategy. No trading endpoints."""
from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass

import aiohttp
import numpy as np
import pandas as pd

from src.research.daily_history import SYMBOLS

HOUR = 3_600_000
STEP = 8 * HOUR
DAY = 24 * HOUR
WARMUP = 200 * DAY
BINANCE = "Binance USDⓈ-M"
HYPERLIQUID = "Hyperliquid"


def utc_ms() -> int:
    return time.time_ns() // 1_000_000


@dataclass(frozen=True)
class Market:
    venue: str
    daily: pd.DataFrame
    opens: pd.DataFrame
    funding: pd.DataFrame
    high: np.ndarray
    low: np.ndarray
    last_funding_ms: int
    received_at_ms: int


def _bars(rows, start, end, interval, coin=None):
    """Use only the last opening print, never the running high or low."""
    values = []
    for row in rows:
        stamp = int(row["t"] if coin else row[0])
        if stamp > end:
            break
        if stamp != start + len(values) * interval:
            raise ValueError("Non-contiguous candles")
        if coin:
            if row["s"] != coin or row["i"] != "4h":
                raise ValueError("Wrong Hyperliquid contract")
            o, h, l, close = row["o"], row["h"], row["l"], row["T"]
        else:
            o, h, l, close = row[1], row[2], row[3], row[6]
        if int(close) != stamp + interval - 1:
            raise ValueError("Wrong interval")
        o = float(o)
        h, l = (float(h), float(l)) if stamp < end else (o, o)
        if not (0 < l <= o <= h and math.isfinite(h)):
            raise ValueError("Invalid range")
        values.append((o, h, l))
    if not values or start + (len(values)-1)*interval != end:
        raise ValueError("Missing candles")
    return np.array(values)


def _assemble(venue, start, end, sides, received):
    index = pd.date_range(pd.Timestamp(start, unit="ms", tz="UTC"),
                          pd.Timestamp(end, unit="ms", tz="UTC"), freq="8h")
    days = pd.date_range(index[0] - pd.Timedelta(milliseconds=WARMUP), index[-1].normalize(), freq="D")
    daily, bars, rates, published = zip(*sides)
    return Market(venue,
                  pd.DataFrame(np.column_stack(daily), index=days, columns=SYMBOLS),
                  pd.DataFrame(np.column_stack([b[:, 0] for b in bars]), index=index, columns=SYMBOLS),
                  pd.DataFrame(np.column_stack(rates), index=index, columns=SYMBOLS),
                  np.column_stack([b[:-1, 1] for b in bars]),
                  np.column_stack([b[:-1, 2] for b in bars]),
                  max(published), received)


class CalendarFeed:
    """One venue for the entire history and session. No spliced time series."""

    def __init__(self, source="binance"):
        if source not in ("binance", "hyperliquid", "auto"):
            raise ValueError("Unknown portfolio data source")
        self.source = source
        self.venue = {"binance": BINANCE, "hyperliquid": HYPERLIQUID}.get(source)
        self._rates = {}
        self._next_request = 0.

    async def _get(self, session, path, **params):
        async with session.get("https://fapi.binance.com/fapi/v1/" + path,
                               params=params, allow_redirects=False) as response:
            response.raise_for_status()
            return await response.json()

    async def _info(self, session, payload):
        # Pace the one-off hourly funding backfill, leaving headroom for the analyzer.
        await asyncio.sleep(max(0., self._next_request - time.monotonic()))
        self._next_request = time.monotonic() + (6. if payload["type"] == "candleSnapshot" else 4.)
        async with session.post("https://api.hyperliquid.xyz/info", json=payload,
                                allow_redirects=False) as response:
            response.raise_for_status()
            return await response.json()

    async def _funding(self, session, venue, symbol, start, end, cutoff):
        # Only known payments. An incomplete slot is never substituted with zero.
        step = HOUR if venue == HYPERLIQUID else STEP
        key = (venue, symbol)
        known = self._rates[key] = {k: v for k, v in self._rates.get(key, {}).items() if k >= start}
        cursor = start
        while cursor <= end and cursor in known:
            cursor += step
        while cursor <= end:
            if venue == HYPERLIQUID:
                rows = await self._info(session, dict(type="fundingHistory", coin=symbol,
                                                      startTime=cursor, endTime=cutoff))
            else:
                rows = await self._get(session, "fundingRate", symbol=symbol,
                                       startTime=cursor, endTime=cutoff, limit=1000)
            if not rows:
                raise ValueError("Settlement pending")
            batch = {}
            for row in rows:
                timestamp = int(row["time" if venue == HYPERLIQUID else "fundingTime"])
                rate = float(row["fundingRate"])
                asset = row["coin" if venue == HYPERLIQUID else "symbol"]
                if (asset != symbol or cursor > end or timestamp > cutoff or
                        not 0 <= timestamp - cursor <= 60_000 or
                        not math.isfinite(rate) or abs(rate) >= 1):
                    raise ValueError("Invalid funding series")
                batch[cursor] = (timestamp, rate)
                cursor += step
            known.update(batch)
        # Hyperliquid pays hourly. In the 8h approximation sum rates over (t-8h,t]
        # and mark at t. The very first payment is never used (starts flat).
        if venue == HYPERLIQUID:
            rates = [0.] + [sum(known[t-j*HOUR][1] for j in range(8))
                            for t in range(start+STEP, end+1, STEP)]
        else:
            rates = [known[t][1] for t in range(start, end+1, STEP)]
        return rates, known[end][0]

    async def _side(self, session, venue, pair, start, end, cutoff):
        warmup = start - WARMUP
        if venue == HYPERLIQUID:
            symbol = pair.removesuffix("USDT")
            rows = await self._info(session, dict(type="candleSnapshot", req=dict(
                coin=symbol, interval="4h", startTime=warmup, endTime=cutoff)))
            raw = _bars(rows, warmup, end, 4*HOUR, symbol)
            days = raw[::6, 0]
            raw = raw[WARMUP // (4*HOUR):]
            bars = raw[::2].copy()
            bars[:-1, 1] = np.maximum(bars[:-1, 1], raw[1::2, 1])
            bars[:-1, 2] = np.minimum(bars[:-1, 2], raw[1::2, 2])
        else:
            symbol = pair
            rows = await self._get(session, "klines", symbol=symbol, interval="8h",
                                   startTime=start, endTime=cutoff, limit=1500)
            bars = _bars(rows, start, end, STEP)
            warm = await self._get(session, "klines", symbol=symbol, interval="1d",
                                   startTime=warmup, endTime=start-1, limit=WARMUP // DAY)
            days = np.r_[_bars(warm, warmup, start-DAY, DAY)[:, 0], bars[::3, 0]]
        rates, timestamp = await self._funding(session, venue, symbol, start, end, cutoff)
        return days, bars, rates, timestamp

    async def load(self, cutoff):
        end = cutoff // STEP * STEP
        month = pd.Timestamp(end, unit="ms", tz="UTC").normalize().replace(day=1)
        start = (month - pd.DateOffset(months=10)).value // 1_000_000
        venue = self.venue or BINANCE
        timeout = aiohttp.ClientTimeout(total=10, connect=5)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            try:
                sides = [await self._side(session, venue, symbol, start, end, cutoff) for symbol in SYMBOLS]
            except aiohttp.ClientResponseError as error:
                if error.status != 451 or self.venue is not None:
                    raise
                # Only on first startup when the configured auto source is unavailable.
                # Never switch the active book due to a delayed bar or transient failure.
                self.venue = venue = HYPERLIQUID
                sides = [await self._side(session, venue, symbol, start, end, cutoff) for symbol in SYMBOLS]
        self.venue = venue
        return _assemble(venue, start, end, sides, utc_ms())

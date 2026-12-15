"""Verify published Binance USD-M funding payments for a closed observation."""
from __future__ import annotations

import math

import aiohttp

from .relative_feed import BASES, HOUR_MS


_URL = "https://fapi.binance.com/fapi/v1/fundingRate"
_JITTER_MS = 60_000
_PAD_MS = 8 * HOUR_MS + 2 * _JITTER_MS


def _number(value) -> float:
    if type(value) not in (str, int, float):
        raise ValueError("Missing or invalid funding value")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError("Funding value out of range") from exc
    if not math.isfinite(result):
        raise ValueError("Non-finite funding value")
    return result


def _payments(rows, symbol, start, end, entry, exit_) -> list[tuple[int, float, float]]:
    if not isinstance(rows, list) or not rows:
        raise ValueError("No funding history")
    previous = step = None
    payments = []
    for row in rows:
        if (not isinstance(row, dict) or row.get("symbol") != symbol
                or row.get("rateType", "Regular") != "Regular"):
            raise ValueError("Unexpected funding record")
        stamp = row.get("fundingTime")
        if type(stamp) is not int or not start <= stamp <= end:
            raise ValueError("Funding time outside requested window")
        # Normalize only for completeness checks. The original timestamp decides
        # whether this payment belongs to the position and is returned unchanged.
        hour = (stamp + HOUR_MS // 2) // HOUR_MS
        if abs(stamp - hour * HOUR_MS) > _JITTER_MS:
            raise ValueError("Funding timestamp off hourly grid")
        if previous is not None:
            gap = hour - previous
            # A change in spacing can also be a missing payment. Do not settle
            # an ambiguous observation using only this one history response.
            if gap not in (1, 2, 4, 8) or step is not None and gap != step:
                raise ValueError("Duplicate, missing or irregular funding slots")
            step = gap
        previous = hour
        rate = _number(row.get("fundingRate"))
        mark = _number(row.get("markPrice"))
        if abs(rate) >= 1 or mark <= 0:
            raise ValueError("Invalid funding rate or mark")
        if entry < stamp <= exit_:
            payments.append((stamp, rate, mark))
    if rows[0]["fundingTime"] > entry or rows[-1]["fundingTime"] <= exit_ or not payments:
        raise ValueError("Funding history does not bracket the observation")
    return payments


async def fetch_funding(base: str, entry_ms: int, exit_ms: int,
                        now_ms: int) -> list[tuple[int, float, float]]:
    """Return original UTC ms, signed rate and mark for every payment in (entry, exit].

    Requires a confirmed event on each side, including one strictly after exit.
    Incomplete series raise ValueError. Network failures propagate to the caller.
    """
    if (base not in BASES or any(type(t) is not int for t in (entry_ms, exit_ms, now_ms))
            or not 0 <= entry_ms < exit_ms < now_ms or exit_ms - entry_ms > 30 * 24 * HOUR_MS):
        raise ValueError("Invalid closed funding observation")
    symbol = base + "USDT"
    start = max(0, entry_ms - _PAD_MS)
    end = min(now_ms, exit_ms + _PAD_MS)
    # Even hourly funding fits on one page. Smaller requests use the lighter
    # Binance rate-limit bucket for both scheduled holding periods.
    limit = 200 if end - start < 199 * HOUR_MS else 1000
    params = dict(symbol=symbol, startTime=start, endTime=end, limit=limit)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
        async with session.get(_URL, params=params, allow_redirects=False) as response:
            response.raise_for_status()
            if response.status != 200:
                raise ValueError("Unexpected funding response status")
            rows = await response.json()
    return _payments(rows, symbol, start, end, entry_ms, exit_ms)

import asyncio

import aiohttp
import pytest

from src.service.forward_funding import fetch_funding


HOUR = 3_600_000
ENTRY = 480_000 * HOUR
EXIT = ENTRY + 24 * HOUR
NOW = EXIT + 10 * HOUR


def payment(hour, offset=0, **changes):
    row = dict(symbol="SOLUSDT", fundingTime=ENTRY + hour * HOUR + offset,
               fundingRate="-0.0001", markPrice="102.25", rateType="Regular")
    return {**row, **changes}


@pytest.fixture
def api(monkeypatch):
    class PublicHistory:
        status = 200
        rows = [payment(h) for h in range(0, 33, 8)]
        calls = []

        def __call__(self, *, timeout):
            assert 0 < timeout.total <= 10
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        def get(self, url, *, params, allow_redirects):
            assert url == "https://fapi.binance.com/fapi/v1/fundingRate"
            assert allow_redirects is False
            self.calls.append(params)
            return self

        def raise_for_status(self):
            if self.status >= 400:
                raise aiohttp.ClientError("Unavailable")

        async def json(self):
            if isinstance(self.rows, BaseException):
                raise self.rows
            return self.rows

    stub = PublicHistory()
    monkeypatch.setattr(aiohttp, "ClientSession", stub)
    return stub


@pytest.mark.parametrize("hours,step", [(24, 1), (24, 2), (72, 4), (72, 8), (720, 1)])
async def test_exact_boundaries_signed_rates_and_single_page(api, hours, step):
    exit_ms = ENTRY + hours * HOUR
    now = exit_ms + step * HOUR
    api.rows = [payment(h) for h in range(0, hours+step+1, step)]
    api.rows[1]["fundingRate"] = ".0002"
    api.rows[2]["fundingRate"] = "0"
    del api.rows[2]["rateType"]
    actual = await fetch_funding("SOL", ENTRY, exit_ms, now)
    assert len(api.calls) == 1
    params, = api.calls
    assert params["symbol"] == "SOLUSDT" and params["startTime"] <= ENTRY - 8 * HOUR
    assert params["endTime"] == now and params["limit"] == (1000 if hours > 72 else 200)
    assert actual == [(r["fundingTime"], float(r["fundingRate"]), 102.25) for r in api.rows[1:-1]]
    assert actual[-1][0] == exit_ms


async def test_jitter_never_moves_payments_across_either_boundary(api):
    api.rows = [payment(-8, -2000), payment(0, 5), payment(8, -1000),
                payment(16, 23), payment(24, 1)]
    assert await fetch_funding("SOL", ENTRY, EXIT, EXIT + 1) == [
        (ENTRY + 5, -.0001, 102.25), (ENTRY + 8*HOUR - 1000, -.0001, 102.25),
        (ENTRY + 16*HOUR + 23, -.0001, 102.25),
    ]


@pytest.mark.parametrize("change", [
    lambda r: None, lambda r: {}, lambda r: [], lambda r: r[1:], lambda r: r[:-1],
    lambda r: r[:2]+r[3:], lambda r: r+[r[-1]], lambda r: r[::-1],
    lambda r: r[:2]+[payment(8, 1)]+r[2:],
    lambda r: [payment(h) for h in (0, 4, 8, 16, 20, 24, 28)],
    lambda r: [payment(h) for h in range(0, 28, 3)],
    lambda r: [payment(h, 90_000) for h in range(-8, 25, 8)],
    lambda r: [None]+r[1:], lambda r: r[:-1]+[payment(32, markPrice=None)],
    *[lambda r, d=d: [r[0], payment(8, **d)] + r[2:] for d in (
        dict(symbol="BTCUSDT"), dict(symbol="SOLUSDC"), dict(rateType="Special"),
        dict(markPrice=""), dict(markPrice="inf"), dict(markPrice=-1), dict(markPrice=0),
        dict(fundingRate=None), dict(fundingRate="NaN"), dict(fundingRate=True),
        dict(fundingRate="1.0"), dict(fundingTime=str(ENTRY + 8*HOUR)), dict(fundingTime=False),
    )],
])
async def test_unconfirmed_or_malformed_records_never_settle(api, change):
    api.rows = change(api.rows)
    with pytest.raises(ValueError):
        await fetch_funding("SOL", ENTRY, EXIT, NOW)


async def test_future_confirmation_and_absent_payments_are_not_zero(api):
    with pytest.raises(ValueError):
        await fetch_funding("SOL", ENTRY, EXIT, EXIT + 8*HOUR - 1)
    api.rows = [payment(0), payment(8)]
    with pytest.raises(ValueError):
        await fetch_funding("SOL", ENTRY, ENTRY + HOUR, NOW)


@pytest.mark.parametrize("args", [
    ("SOLUSDT", ENTRY, EXIT, NOW), ("", ENTRY, EXIT, NOW), ("SOL", ENTRY, ENTRY, NOW),
    ("SOL", ENTRY, EXIT, EXIT), ("SOL", ENTRY, EXIT, ENTRY), ("SOL", False, EXIT, NOW),
    ("SOL", ENTRY, ENTRY + 720*HOUR + 1, ENTRY + 730*HOUR),
])
async def test_invalid_requests_do_not_use_network(api, args):
    with pytest.raises(ValueError):
        await fetch_funding(*args)
    assert not api.calls


async def test_no_redirect_follow_transport_or_cancellation_swallowing(api):
    api.status = 302
    with pytest.raises(ValueError):
        await fetch_funding("SOL", ENTRY, EXIT, NOW)
    api.status = 429
    with pytest.raises(aiohttp.ClientError):
        await fetch_funding("SOL", ENTRY, EXIT, NOW)
    api.status = 200
    for error in (TimeoutError, asyncio.CancelledError):
        api.rows = error()
        with pytest.raises(error):
            await fetch_funding("SOL", ENTRY, EXIT, NOW)
    assert len(api.calls) == 4

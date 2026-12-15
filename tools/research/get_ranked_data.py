"""Reproduce the 2026-01-01 through 2026-12-13 UTC Binance USD-M replay inputs.

Run python tools/research/get_ranked_data.py FOLDER [--verify-only].
The original loader expects 01–11.zip for monthly klines, 12.json for the
partial December klines, and 13.json for funding over the entire period.
Use --prior for the separate 2025 check with a full December archive.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile

import aiohttp


REPORT = Path(__file__).resolve().parents[2] / "reports" / "ranked-study.json"
ARCHIVE = "https://data.binance.vision/data/futures/um/monthly/klines"
API = "https://fapi.binance.com/fapi/v1"
START, DECEMBER, END = (
    int(datetime(2026, month, day, tzinfo=timezone.utc).timestamp() * 1000)
    for month, day in ((1, 1), (12, 1), (12, 14))
)
STEP = 15 * 60 * 1000


async def get(session, url, **params):
    async with session.get(url, params=params, allow_redirects=False) as response:
        if response.status != 200:
            raise ValueError(f"{url} returned HTTP {response.status}")
        return await response.read()


async def download(session, symbol, part, filename, *, prior=False):
    if part < 12 or (prior and part == 12):
        url = f"{ARCHIVE}/{symbol}/15m/{filename}"
        payload = await get(session, url)
        published = (await get(session, url + ".CHECKSUM")).decode("ascii").split()
        if not published or published[0].lower() != sha256(payload).hexdigest():
            raise ValueError(f"Binance checksum mismatch for {filename}")
        return payload
    if part == 12:
        rows = json.loads(await get(session, API + "/klines", symbol=symbol, interval="15m",
                                    startTime=DECEMBER, endTime=END - 1, limit=1500))
        if [row[0] for row in rows] != list(range(DECEMBER, END, STEP)):
            raise ValueError(f"Incomplete December candles for {symbol}")
    else:
        rows = []
        cursor = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp()*1000) if prior else START
        stop = START if prior else END
        while cursor < stop:
            page = json.loads(await get(session, API + "/fundingRate", symbol=symbol,
                                        startTime=cursor, endTime=stop - 1, limit=1000))
            for record in page:
                stamp = int(record["fundingTime"])
                if record["symbol"] != symbol or not cursor <= stamp < stop:
                    raise ValueError(f"Unexpected funding row for {symbol}")
                rows.append({key: record[key] for key in
                             ("symbol", "fundingTime", "fundingRate", "markPrice", "rateType")})
                cursor = stamp + 1
            if len(page) < 1000:
                break
    return json.dumps(rows, allow_nan=False).encode("ascii")


def verify(filename, payload, expected):
    if sha256(payload).hexdigest() != expected:
        raise ValueError(f"{filename} differs from the frozen study. Existing data left unchanged.")
    if filename.endswith(".zip"):
        with ZipFile(io.BytesIO(payload)) as archive:
            if len(archive.infolist()) != 1 or archive.testzip() is not None:
                raise ValueError(f"Invalid archive {filename}")


async def collect(folder, verify_only=False, timeout=15, prior=False):
    study = json.loads(REPORT.read_text(encoding="utf-8"))
    hashes = study["prior"]["sha256"] if prior else study["sha256"]
    if not verify_only:
        folder.mkdir(parents=True, exist_ok=True)

    async def one_symbol(session, symbol):
        if not symbol.isalnum() or not symbol.endswith("USDT"):
            raise ValueError("Invalid study symbol")
        for part in range(1, 14):
            suffix = "zip" if part < 12 or (prior and part == 12) else "json"
            name = f"{symbol}-15m-{2025 if prior else 2026}-{part:02}.{suffix}"
            path = folder / name
            if verify_only or path.exists():
                verify(name, path.read_bytes(), hashes[name])
                continue
            payload = await download(session, symbol, part, name, prior=prior)
            verify(name, payload, hashes[name])
            with NamedTemporaryFile(dir=folder, delete=False) as tmp:
                tmp.write(payload)
            Path(tmp.name).replace(path)

    if verify_only:
        for symbol in study["symbols"]:
            await one_symbol(None, symbol)
    else:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout),
                                         connector=aiohttp.TCPConnector(limit=4)) as session:
            await asyncio.gather(*(one_symbol(session, symbol) for symbol in study["symbols"]))
    print(f"Verified {len(study['symbols']) * 13} inputs in {folder}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Local research inputs for src.research.ranked_study")
    parser.add_argument("--verify-only", action="store_true", help="Check all hashes offline, without writes")
    parser.add_argument("--prior", action="store_true", help="Separate check on 2025 data")
    parser.add_argument("--timeout", type=int, default=15, help="Timeout in seconds per request (1–60)")
    args = parser.parse_args()
    if not 1 <= args.timeout <= 60:
        parser.error("--timeout must be 1–60 seconds")
    try:
        asyncio.run(collect(args.folder, args.verify_only, args.timeout, args.prior))
    except (OSError, aiohttp.ClientError, BadZipFile, ValueError, TypeError, KeyError, IndexError) as error:
        parser.exit(1, f"Could not verify study inputs: {error or type(error).__name__}\n")

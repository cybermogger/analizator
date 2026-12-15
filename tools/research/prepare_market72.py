"""Reproduce the 15-minute Binance USD-M panels from the repository root.

python -m tools.research.prepare_market72 SOURCE OUTPUT --panel main
python -m tools.research.prepare_market72 SOURCE OUTPUT --panel extra --offline

Use separate input and output directories. Online mode fetches missing files
from Binance only. Offline mode uses local archives, REST responses and exact
gap repairs. Both modes check the numeric contents against frozen SHA-256s.
Main outputs are OUTPUT/public-YEAR.npz, controls OUTPUT/extra/public-YEAR.npz.
UTC coverage ends at year end or 2026-12-13 inclusive. Column carry contains
cumulative funding per unit. Historical empty mark prices use the contract
open at the payment boundary. No missing candle or rate is interpolated.
"""
import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
from zipfile import BadZipFile

import aiohttp
import numpy as np
import pandas as pd

from src.research.ranked_study import SYMBOLS, load
from tools.research import get_ranked_data as source

EXTRA = 'BTC BCH TRX ETC XLM ATOM UNI AAVE NEAR'.split()
FIELDS = ('open', 'close', 'volume', 'carry')
COLS = ['open_time', 'open', 'high', 'low', 'close', 'volume', 'close_time']
# Hash the arrays in FIELDS order followed by UTC datetime64[ms] and symbols.
# NPZ headers and ZIP metadata may differ between NumPy releases.
EXPECTED = {
    'main': {
        2021: 'f9b359995b3463eec7023be4e7a4c39808bd01e97b7cc368b25f12a5cbb33f0d',
        2022: '0892179acc3f4a62cd09102ce096ca77f7665061757efe5e5e476b277d71f8e9',
        2023: 'd056581507d3c3fb7ecaf2968f09a815144473e8f164d5ba666291340dd3d0fc',
        2024: 'de3c92e1173f2312dcd88920744fda86895b0bb2ba3292cad73567a2dda182a0',
        2025: '63aa2d1493a1829c37786ba955ba4d8261cf80954b4832a547a45ce028d92c74',
        2026: '758b15c958e297f99ed8ea74ffffc692e71d6316154cffe6e2ab759ed135386e',
    },
    'extra': {
        2023: '3ef3239d34249097b451b98ae2a519e0cb2c54ac6aa3427b2e14fd1d43246e40',
        2024: '0e31aeef4034bce750e13a2b02636b7bee02339c5e03d95033c455df8521b553',
        2025: 'a42921bac850ce001b17df35b1b4186f51a30b4960b97c779dd1fab63b4cc0cf',
        2026: '14dfe261bcca8f022e1fbeed0962bbbdf2248d28971215d5bd86173f2d7f66b3',
    },
}


def grid(year):
    stop = '2026-12-14' if year == 2026 else f'{year+1}-01-01'
    return pd.date_range(f'{year}-01-01', stop, inclusive='left', freq='15min', tz='UTC')


def symbols(panel, year):
    if panel == 'extra':
        return [coin + 'USDT' for coin in EXTRA]
    return [s for s in SYMBOLS if year >= 2024 or s != 'SUIUSDT']


def digest(bundle):
    result = sha256()
    for key in (*FIELDS, 'times', 'symbols'):
        values = bundle[key]
        result.update(values.astype(values.dtype.newbyteorder('<'), copy=False).tobytes())
    return result.hexdigest()


def save_new(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as file:
        file.write(payload)


async def funding(session, symbol, index):
    cursor = int(index[0].timestamp()*1000)
    end = int(index[-1].timestamp()*1000) + source.STEP
    records = []
    while cursor < end:
        page = json.loads(await source.get(session, source.API + '/fundingRate', symbol=symbol,
                                           startTime=cursor, endTime=end-1, limit=1000))
        for item in page:
            stamp = int(item['fundingTime'])
            if item['symbol'] != symbol or not cursor <= stamp < end:
                raise ValueError(f'Unexpected funding record for {symbol}')
            records.append(item)
            cursor = stamp + 1
        if len(page) < 1000:
            break
    return json.dumps(records, allow_nan=False).encode()


def cumulative(rows, symbol, opens):
    if not rows or any(row['symbol'] != symbol for row in rows):
        raise ValueError(f'Wrong funding symbol for {symbol}')
    raw = pd.to_datetime([r['fundingTime'] for r in rows], unit='ms', utc=True)
    times = raw.round('15min')
    index = opens.index
    positions = index.get_indexer(times)
    # Eight hours span 32 trading bars on the verified 15-minute grid.
    if (np.max(np.abs((raw-times).total_seconds())) >= 60 or not times.is_unique
            or not times.is_monotonic_increasing or (positions < 0).any()
            or positions[0] != 0 or len(index)-1-positions[-1] >= 32
            or (np.diff(positions) > 32).any()):
        raise ValueError(f'Incomplete funding timeline for {symbol}')
    marks = np.array([float(r['markPrice'] or opens.at[t]) for r, t in zip(rows, times)])
    rates = np.array([float(r['fundingRate']) for r in rows])
    if (marks <= 0).any() or not np.isfinite(marks).all() or not np.isfinite(rates).all():
        raise ValueError(f'Invalid funding values for {symbol}')
    return pd.Series(marks*rates, index=times).reindex(index, fill_value=0.).cumsum()


def api_bars(rows):
    return pd.DataFrame([row[:7] for row in rows], columns=COLS).apply(pd.to_numeric)


async def restore(session, bars, symbol, index, cache, extra):
    expected = index.as_unit('ms').asi8
    actual = bars.open_time.to_numpy()
    if (np.diff(actual) <= 0).any() or not np.isin(actual, expected).all():
        raise ValueError(f'Unexpected candle order for {symbol}')
    gaps = np.flatnonzero(~np.isin(expected, actual))
    for group in np.split(gaps, np.flatnonzero(np.diff(gaps) > 1)+1):
        for offset in range(0, len(group), 1000):
            stamps = expected[group[offset:offset+1000]]
            first, last = map(int, (stamps[0], stamps[-1]))
            stem = '15m-gap' if extra else '15m'
            path = cache / f'{symbol}-{stem}-{first}-{last}.json'
            if path.exists() or session is None:
                raw = path.read_bytes()
            else:
                raw = await source.get(session, source.API + '/klines', symbol=symbol, interval='15m',
                                       startTime=first, endTime=last+source.STEP-1, limit=len(stamps))
            fresh = api_bars(json.loads(raw))
            if not np.array_equal(fresh.open_time, stamps):
                raise ValueError(f'Gap response mismatch for {symbol}')
            bars = pd.concat([bars, fresh], ignore_index=True)
            if not path.exists():
                save_new(path, raw)
    bars = bars.sort_values('open_time')
    if (not np.array_equal(bars.open_time, expected)
            or not np.array_equal(bars.close_time, expected + source.STEP - 1)
            or not np.isfinite(bars.values).all() or (bars.volume < 0).any()
            or (bars.low <= 0).any() or (bars.low > bars[['open', 'close']].min(axis=1)).any()
            or (bars.high < bars[['open', 'close']].max(axis=1)).any()):
        raise ValueError(f'Invalid OHLCV or coverage for {symbol}')
    bars.index = index
    return bars


async def instrument(session, root, year, symbol, panel):
    extra = panel == 'extra' and symbol != 'BTCUSDT'
    folder = root / 'extra' / str(year) if extra else root / {2025:'prevyear', 2026:'study'}.get(year, str(year))
    index = grid(year)
    frames = []
    for part in range(1, 14):
        suffix = 'json' if part == 13 or (year, part) == (2026, 12) else 'zip'
        path = folder / f'{symbol}-15m-{year}-{part:02}.{suffix}'
        if not path.exists():
            if session is None:
                raise FileNotFoundError(path)
            if part == 13:
                raw = await funding(session, symbol, index)
            else:
                # This helper checks Binance's .CHECKSUM before returning ZIPs.
                raw = await source.download(session, symbol, part, path.name, prior=year < 2026)
            save_new(path, raw)
        if part == 13:
            payments = json.loads(path.read_bytes())
        elif suffix == 'json':
            frames.append(api_bars(json.loads(path.read_bytes())))
        else:
            check = path.with_suffix('.zip.CHECKSUM')
            if check.exists():
                source.verify(path.name, path.read_bytes(), check.read_text().split()[0])
            frame = pd.read_csv(path, header=None, names=COLS, usecols=range(7), dtype=str)
            if frame.iloc[0, 0] == 'open_time':
                frame = frame.iloc[1:]
            frames.append(frame.apply(pd.to_numeric))
    bars = await restore(session, pd.concat(frames, ignore_index=True), symbol, index,
                         folder if extra else root / 'cross', extra)
    carry = cumulative(payments, symbol, bars.open)
    if not extra and year >= 2025:
        # Preserve the precise float parser and funding alignment of ranked_study.
        bars, carry = load(folder, symbol, year)
    return bars.assign(carry=carry)


async def build(session, root, output, panel, year):
    name = f'public-{year}.npz'
    path = (output / 'extra' if panel == 'extra' else output) / name
    if path.exists():
        raise FileExistsError(f'Use a fresh output directory. Refusing to replace {path}')
    universe = symbols(panel, year)
    data = await asyncio.gather(*(instrument(session, root, year, s, panel) for s in universe))
    bundle = {k: np.column_stack([f[k].to_numpy(dtype=float) for f in data]) for k in FIELDS}
    bundle.update(times=grid(year).to_numpy('datetime64[ms]'), symbols=np.array(universe))
    actual = digest(bundle)
    if actual != EXPECTED[panel][year]:
        raise ValueError(f'{panel} {year} differs from the frozen study, SHA-256 {actual}')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as out:
        np.savez(out, **bundle)
    print(f'{path} verified {bundle["open"].shape} {actual}', flush=True)


async def main(args):
    years = args.years or list(EXPECTED[args.panel])
    if not set(years) <= EXPECTED[args.panel].keys() or len(set(years)) != len(years):
        raise ValueError('Choose distinct years in 2021–26 for main or 2023–26 for extra')
    if args.offline:
        for year in years:
            await build(None, args.source, args.output, args.panel, year)
    else:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15),
                                         connector=aiohttp.TCPConnector(limit=4)) as session:
            for year in years:
                await build(session, args.source, args.output, args.panel, year)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('source', type=Path, help='Input root with year directories, prevyear, study, cross and extra')
    parser.add_argument('output', type=Path, help='Fresh directory for verified numeric bundles')
    parser.add_argument('--panel', choices=EXPECTED, default='main')
    parser.add_argument('--years', type=int, nargs='+', help='Default is all available years')
    parser.add_argument('--offline', action='store_true', help='Never access the network or write to SOURCE')
    try:
        asyncio.run(main(parser.parse_args()))
    except (OSError, aiohttp.ClientError, BadZipFile, ValueError, TypeError, KeyError, IndexError) as error:
        parser.exit(1, f'Preparation failed: {error or type(error).__name__}\n')

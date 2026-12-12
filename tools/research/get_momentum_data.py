from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import json

from november_check import DATA, audit, get

destination = DATA.parent / 'momentum-data'
destination.mkdir(exist_ok=True)


def collect(symbol):
    for month in ('2026-07', '2026-08', '2026-09', '2026-10', '2026-11'):
        for kind, stem in (('klines', f'{symbol}/4h/{symbol}-4h-{month}'),
                           ('fundingRate', f'{symbol}/{symbol}-fundingRate-{month}')):
            path = destination / (stem.rsplit('/', 1)[-1] + '.zip')
            if path.exists():
                continue
            url = f'https://data.binance.vision/data/futures/um/monthly/{kind}/{stem}.zip'
            cached = DATA / path.name
            payload = cached.read_bytes() if cached.exists() else get(url)
            checksum = get(url + '.CHECKSUM').decode().split()[0]
            if hashlib.sha256(payload).hexdigest() != checksum:
                raise ValueError(f'Checksum mismatch: {url}')
            path.write_bytes(payload)
    for kind, query in (
        ('klines', 'interval=4h&limit=61'), ('fundingRate', 'limit=100'),
    ):
        path = destination / f'{symbol}-{kind}-dec.json'
        if not path.exists():
            url = (f'https://fapi.binance.com/fapi/v1/{kind}?symbol={symbol}&{query}'
                   '&startTime=1796083200000&endTime=1796947200000')
            raw = get(url)
            if not isinstance(json.loads(raw), list):
                raise ValueError(url)
            path.write_bytes(raw)
    print(symbol, flush=True)


def collect_spot(symbol):
    for month in ('2026-07', '2026-08', '2026-09', '2026-10', '2026-11'):
        name = f'{symbol}-4h-{month}.zip'
        path = destination / f'spot-{name}'
        if not path.exists():
            url = f'https://data.binance.vision/data/spot/monthly/klines/{symbol}/4h/{name}'
            raw = get(url)
            if hashlib.sha256(raw).hexdigest() != get(url + '.CHECKSUM').decode().split()[0]:
                raise ValueError(f'Checksum mismatch: {url}')
            path.write_bytes(raw)
    url = (f'https://data-api.binance.vision/api/v3/klines?symbol={symbol}&interval=4h'
           '&limit=61&startTime=1796083200000&endTime=1796947200000')
    raw = get(url)
    if not isinstance(json.loads(raw), list):
        raise ValueError(url)
    (destination / f'spot-{symbol}-dec.json').write_bytes(raw)
    print('spot', symbol, flush=True)


def collect_fresh(symbol):
    # 00:00 UTC on Dec 12 is the last available 4h opening boundary.
    from datetime import datetime
    stop = int(datetime.fromisoformat('2026-12-12T00:01:00+00:00').timestamp()*1000)
    for kind, query in (('klines', 'interval=4h&limit=100'), ('fundingRate', 'limit=100')):
        url = (f'https://fapi.binance.com/fapi/v1/{kind}?symbol={symbol}&{query}'
               f'&startTime=1796083200000&endTime={stop}')
        raw = get(url)
        if not isinstance(json.loads(raw), list):
            raise ValueError(url)
        (destination / f'{symbol}-{kind}-fresh.json').write_bytes(raw)
    print('fresh', symbol, flush=True)


if __name__ == '__main__':
    import sys
    with ThreadPoolExecutor(max_workers=8) as pool:
        if 'spot' in sys.argv:
            list(pool.map(collect_spot, ('BTCUSDT', 'ETHUSDT', 'SOLUSDT')))
        elif 'fresh' in sys.argv:
            list(pool.map(collect_fresh, audit.SYMBOLS))
        else:
            list(pool.map(collect, audit.SYMBOLS))

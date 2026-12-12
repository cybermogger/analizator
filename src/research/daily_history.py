"""Download and verify monthly Binance USD-M daily bars and funding archives."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import subprocess
import sys

import pandas as pd

SYMBOLS = ('BTCUSDT', 'ETHUSDT')
MONTHS = tuple(pd.period_range('2020-01', '2026-11', freq='M').astype(str))


def fetch(url):
    return subprocess.run(
        ['curl', '--fail', '--silent', '--show-error', '--max-time', '12',
         '--retry', '2', url], capture_output=True, check=True, timeout=45,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    ).stdout


def archive(folder, symbol, month, kind):
    name = f'{symbol}-{kind}-{month}.zip'
    file = folder / name
    digest_file = folder / (name + '.CHECKSUM')
    subpath = f'fundingRate/{symbol}' if kind == 'fundingRate' else f'klines/{symbol}/{kind}'
    url = f'https://data.binance.vision/data/futures/um/monthly/{subpath}/{name}'
    digest = digest_file.read_text().strip() if digest_file.exists() else fetch(url + '.CHECKSUM').decode().split()[0]
    data = file.read_bytes() if file.exists() else fetch(url)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f'Checksum failed for {name}')
    if not file.exists():
        file.write_bytes(data)
    digest_file.write_text(digest)
    return file


def download(folder):
    folder.mkdir(exist_ok=True, parents=True)
    with ThreadPoolExecutor(max_workers=16) as pool:
        jobs = [pool.submit(archive, folder, symbol, month, kind)
                for month in MONTHS for symbol in SYMBOLS for kind in ('1d', 'fundingRate')]
        for i, job in enumerate(jobs, 1):
            try:
                job.result()
            except Exception as exc:
                print(str(exc), flush=True)
            if i % 40 == 0:
                print(i, 'of', len(jobs), flush=True)
    missing = [f'{s}-{k}-{m}.zip' for s in SYMBOLS for m in MONTHS for k in ('1d', 'fundingRate')
               if not (folder / f'{s}-{k}-{m}.zip').exists()]
    if missing:
        raise RuntimeError(missing)


if __name__ == '__main__':
    download(Path(sys.argv[1]))

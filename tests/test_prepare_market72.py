"""Offline tests for the two historical panels. All inputs are synthetic."""
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from tools.research import prepare_market72 as prep


INDEX = pd.date_range('2021-01-01', periods=65, freq='15min', tz='UTC')
SYMBOL = 'BTCUSDT'
MS = INDEX.as_unit('ms').asi8.tolist()


def bars():
    return [[t, '100', '104', '98', '102', '42', t + 899999] for t in MS]


def payments():
    return [dict(symbol=SYMBOL, fundingTime=MS[i]+3, fundingRate='.001',
                 markPrice='' if not i else '90') for i in [0, 32, 64]]


def test_universe_and_utc_boundaries():
    assert prep.grid(2024).size == 366*96
    assert prep.grid(2026)[-1] == pd.Timestamp('2026-12-13 23:45', tz='UTC')
    assert 'SUIUSDT' not in prep.symbols('main', 2023)
    assert 'SUIUSDT' in prep.symbols('main', 2024)
    extra = prep.symbols('extra', 2026)
    assert len(extra) == 9 and extra[0] == SYMBOL
    assert set(extra).intersection(prep.symbols('main', 2026)) == {SYMBOL}


@pytest.mark.asyncio
@pytest.mark.parametrize('extra', [False, True])
async def test_exact_gap_recovery_from_local_inputs_only(tmp_path, extra):
    rows = bars()
    frame = prep.api_bars(rows[:3]+rows[5:])
    with pytest.raises(FileNotFoundError):
        await prep.restore(None, frame, SYMBOL, INDEX, tmp_path, extra)
    suffix = '15m-gap' if extra else '15m'
    path = tmp_path / f'{SYMBOL}-{suffix}-{MS[3]}-{MS[4]}.json'
    path.write_text(json.dumps(rows[3:5]))
    full = await prep.restore(None, frame, SYMBOL, INDEX, tmp_path, extra)
    assert full.index.equals(INDEX)
    np.testing.assert_array_equal(full.open_time, MS)
    path.write_text(json.dumps(rows[2:4]))
    with pytest.raises(ValueError, match='Gap response'):
        await prep.restore(None, frame, SYMBOL, INDEX, tmp_path, extra)


@pytest.mark.asyncio
@pytest.mark.parametrize('column,value', [(0, MS[0]), (1, 200.), (4, 97.), (5, -1), (6, 0)])
async def test_reject_duplicate_and_malformed_ohlcv(column, value, tmp_path):
    rows = bars()
    rows[1][column] = value
    with pytest.raises(ValueError):
        await prep.restore(None, prep.api_bars(rows), SYMBOL, INDEX, tmp_path, False)


def test_funding_boundary_marks_and_historical_open_fallback():
    carry = prep.cumulative(payments(), SYMBOL, pd.Series(100., index=INDEX))
    np.testing.assert_allclose(carry.iloc[[0,31,32,63,64]], [.1,.1,.19,.19,.28])


@pytest.mark.parametrize('change', [
    {'symbol': 'ETHUSDT'}, {'fundingTime': MS[32]+60000}, {'fundingTime': MS[0]},
    {'fundingRate': 'nan'}, {'markPrice': '0'},
])
def test_bad_funding_or_missing_boundary_is_not_filled(change):
    rows = payments()
    rows[1].update(change)
    opens = pd.Series(100., index=INDEX)
    with pytest.raises(ValueError):
        prep.cumulative(rows, SYMBOL, opens)
    with pytest.raises(ValueError):
        prep.cumulative(payments()[::2], SYMBOL, opens)


@pytest.mark.asyncio
async def test_offline_never_opens_session_or_writes_sources(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Network session in offline mode')

    monkeypatch.setattr(prep.aiohttp, 'ClientSession', forbidden)
    args = SimpleNamespace(offline=True, source=tmp_path/'missing', output=tmp_path/'new',
                           panel='main', years=[2024])
    with pytest.raises(FileNotFoundError):
        await prep.main(args)
    assert not list(tmp_path.iterdir())
    args.panel, args.years = 'extra', [2021]
    with pytest.raises(ValueError):
        await prep.main(args)


@pytest.mark.asyncio
async def test_bundle_digest_and_no_overwrite(tmp_path, monkeypatch):
    frame = prep.api_bars(bars())
    frame.index = INDEX
    frame['carry'] = 0.

    async def fixture(*args):
        return frame

    monkeypatch.setattr(prep, 'instrument', fixture)
    monkeypatch.setattr(prep, 'grid', lambda year: INDEX)
    monkeypatch.setattr(prep, 'symbols', lambda panel, year: [SYMBOL])
    args = (None, tmp_path/'input', tmp_path, 'main', 2024)
    with pytest.raises(ValueError, match='frozen study'):
        await prep.build(*args)
    assert not list(tmp_path.iterdir())
    data = {k: frame[[k]].to_numpy(dtype=float) for k in prep.FIELDS}
    data.update(times=INDEX.to_numpy('datetime64[ms]'), symbols=np.array([SYMBOL]))
    monkeypatch.setitem(prep.EXPECTED['main'], 2024, prep.digest(data))
    await prep.build(*args)
    with np.load(tmp_path/'public-2024.npz', allow_pickle=False) as bundle:
        assert set(bundle.files) == set(data)
        assert prep.digest(bundle) == prep.digest(data)
    with pytest.raises(FileExistsError):
        await prep.build(*args)

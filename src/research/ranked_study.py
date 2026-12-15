"""Offline Binance USD-M replay of individual opportunities, not a reconstruction of user fills."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .signal_audit import SYMBOLS

COST = .00075  # 5 bp taker plus 2.5 bp spread/slippage allowance, each fill
CAPITAL = 1000.
PERIODS = {
    'prior': ('2025-01-05', '2026-01-01'),
    'design': ('2026-01-05', '2026-07-01'),
    'validation': ('2026-07-01', '2026-10-01'),
    'test': ('2026-10-01', '2026-12-14'),
}


def load(folder: Path, symbol: str, year=2026):
    prefix = f'{symbol}-15m-{year}-'
    frames = [pd.read_csv(folder / f'{prefix}{month:02}.zip') for month in range(1, 12)]
    if year == 2025:
        frames.append(pd.read_csv(folder / (prefix + '12.zip')))
    else:
        frames.append(pd.DataFrame(json.loads((folder / (prefix + '12.json')).read_text()),
                                   columns=frames[0].columns))
    bars = pd.concat(frames, ignore_index=True)
    index = pd.to_datetime(bars.open_time, unit='ms', utc=True)
    bars = bars[['open', 'close', 'volume']].astype(float)
    bars.index = index
    stop = PERIODS['prior' if year == 2025 else 'test'][1]
    expected = pd.date_range(f'{year}-01-01', stop, freq='15min', inclusive='left', tz='UTC')
    if (not bars.index.equals(expected) or not np.isfinite(bars.values).all()
            or (bars[['open', 'close']] <= 0).any().any() or (bars.volume < 0).any()):
        raise ValueError(f'Bad candles for {symbol}')
    rows = json.loads((folder / (prefix + '13.json')).read_text())
    if not rows or any(r['symbol'] != symbol or float(r['markPrice']) <= 0 for r in rows):
        raise ValueError(f'Bad funding for {symbol}')
    stamps = pd.to_datetime([r['fundingTime'] for r in rows], unit='ms', utc=True).round('s')
    funding = pd.Series([float(r['fundingRate'])*float(r['markPrice']) for r in rows], index=stamps)
    if (not stamps.is_unique or not stamps.is_monotonic_increasing or not stamps.isin(expected).all()
            or (stamps[1:]-stamps[:-1]).max() > np.timedelta64(8,'h')
            or not np.isfinite(funding.values).all() or stamps[0] != expected[0]
            or expected[-1] - stamps[-1] >= np.timedelta64(8,'h')):
        raise ValueError(f'Bad funding for {symbol}')
    # A fill at a funding boundary follows the funding payment for the prior position.
    return bars, funding.reindex(expected, fill_value=0.).cumsum()


def features(bars):
    """Align right edges so a 4h trend only changes after all 16 bars have closed."""
    f = pd.DataFrame(index=bars.index)
    for rule, name in [('15min', 'fast'), ('1h', 'mid'), ('4h', 'slow')]:
        candles = bars.resample(rule, label='right', closed='left').agg({'close':'last', 'volume':'sum'})
        close, volume = candles.close, candles.volume
        f[name] = np.sign(close.diff(19)).reindex(f.index, method='ffill')
        if name == 'fast':
            f['move'] = close.pct_change(4)
            f['vol'] = np.log(close).diff().rolling(20).std()
            f['volume'] = volume / volume.shift().rolling(20).median().replace(0, np.nan)
    return f


def candidates(f):
    votes = f.fast + f.mid + f.slow
    frames = f[['fast','mid','slow']]
    side = (frames.eq(1).sum(axis=1) >= 2).astype(int) - (frames.eq(-1).sum(axis=1) >= 2).astype(int)
    same = votes.abs().eq(3)
    move = f.move * side
    shock = f.move.abs().ge(4*f.vol) & f.volume.ge(1.5) & (f.move.abs() >= .01)
    return {
        'votes': side,
        'unanimous': side.where(same, 0),
        'continuation': side.where(same & (move > .002) & (move < 3*f.vol) & (f.volume >= 1), 0),
        'pullback': side.where((f.mid == f.slow) & (move < -2*f.vol) & (move > -4*f.vol), 0),
        'breakout': side.where(same & shock & (move > 0), 0),
        'exhaustion': -side.where(same & shock & (move > 0), 0),
        'reversal': -np.sign(f.move).where(shock, 0),
    }


def relative_fade(bars, btc):
    """Frozen after Jan–Sep comparison. Evaluate once at the hourly close."""
    def hourly(frame):
        return frame.resample('1h', label='right', closed='left').agg({'close':'last','volume':'sum'})
    a = hourly(bars)
    ratio = np.log(a.close / hourly(btc).close)
    move = ratio.diff(4)
    sigma = ratio.diff().shift(4).rolling(32).std()
    volume = a.volume / a.volume.shift().rolling(32).median().replace(0, np.nan)
    mask = ((sigma > 0) & (move.abs() >= 6*sigma) & (volume >= 2)
            & (a.close.pct_change(4).abs() >= .015))
    return -np.sign(move).where(mask, 0).reindex(bars.index, fill_value=0)


def outcomes(price, carry, length, delay=1, stress=1.):
    """Decision at the candle boundary. Enter at a later opening price."""
    entry, exit_ = price.shift(-delay), price.shift(-delay-length)
    funding = carry.shift(-delay-length) - carry.shift(-delay)
    return (exit_ - entry - funding)/entry, stress*COST*(1+exit_/entry)


def marked_changes(price, carry, side, chosen, length, delay, stress, notional):
    """Mark each 15-minute opening, including funding on positions held into it."""
    entries = np.asarray(chosen, dtype=int) + delay
    exits = entries + length
    if len(entries) and (entries[0] < 0 or exits[-1] >= len(price)
                         or np.any(entries[1:] < exits[:-1])):
        raise ValueError('Overlapping or out-of-range fills')
    px = price.to_numpy(dtype=float)
    units = side.to_numpy()[chosen] * notional / px[entries]
    fills = np.zeros(len(px))
    fills[entries] += units
    fills[exits] -= units
    changes = np.zeros(len(px))
    # Mark and apply any funding before sizing the new position. Entry and
    # exit each pay costs on the notional actually traded at that opening.
    changes[1:] = fills.cumsum()[:-1] * (np.diff(px) - np.diff(carry.to_numpy()))
    changes[entries] -= np.abs(units) * px[entries] * COST * stress
    changes[exits] -= np.abs(units) * px[exits] * COST * stress
    return changes


def marked_summary(changes, index, net):
    """Attribute P&L to the UTC month of each mark, including partial months."""
    np.testing.assert_allclose(changes.sum(), net, rtol=0, atol=1e-7)
    equity = CAPITAL + changes.cumsum()
    peaks = np.maximum.accumulate(np.maximum(CAPITAL, equity))
    drawdown = peaks - equity
    months = pd.Series(changes, index=index).resample('MS').sum()
    months.index = months.index.strftime('%Y-%m')
    return {
        'mtm_dd_usd': round(float(drawdown.max()), 2),
        'mtm_dd_pct': round(float((100 * drawdown / peaks).max()), 3),
        'month_mtm': months.round(2).to_dict(),
        'best_month': months.idxmax(),
        'excluding_best_month': round(float(months.sum() - months.max()), 2),
    }


def evaluate(folder, periods, methods=None, hours=(4, 12, 24), stress=1., delay=1):
    if delay < 1 or any(h < 1 for h in hours) or not np.isfinite(stress) or stress <= 0:
        raise ValueError('Use positive holding times, delay and cost multiplier')
    samples = {}
    marked = {}
    notional = CAPITAL / len(SYMBOLS)
    if 'prior' in periods and len(periods) != 1:
        raise ValueError('Run the 2025 check separately with --periods prior')
    year = 2025 if 'prior' in periods else 2026
    btc, _ = load(folder, 'BTCUSDT', year)
    windows = {key: slice(*(btc.index.searchsorted(pd.Timestamp(t, tz='UTC'))
                            for t in PERIODS[key])) for key in periods}
    for symbol in SYMBOLS:
        bars, carry = load(folder, symbol, year)
        choices = candidates(features(bars))
        choices['relative_fade'] = relative_fade(bars, btc)
        for horizon in hours:
            length = horizon*4
            change, cost = outcomes(bars.open, carry, length, delay, stress)
            for period, window in windows.items():
                # The loader already checks the continuous 15-minute grid.
                eligible = np.zeros(len(bars), dtype=bool)
                eligible[window.start:max(window.start, window.stop-length-delay)] = True
                for name in methods or choices:
                    signal = choices[name]
                    idx = np.flatnonzero(eligible & signal.ne(0))
                    # Per instrument, take only the first available decision while flat.
                    chosen, k = [], 0
                    while k < len(idx):
                        chosen.append(idx[k])
                        k = idx.searchsorted(idx[k]+length+delay)
                    series = (change*signal-cost).iloc[chosen]
                    key = (period,horizon,name)
                    samples.setdefault(key, {})[symbol] = series
                    if key not in marked:
                        marked[key] = np.zeros(len(btc.index[window]))
                    marked[key] += marked_changes(bars.open, carry, signal, chosen, length,
                                                  delay, stress, notional)[window]
    result = {}
    for (period, horizon, name), data in samples.items():
        frame = pd.DataFrame(data).sort_index()
        counts = frame.count().sum()
        if not counts:
            continue
        pnl = frame.sum(axis=1) * notional
        eq = CAPITAL+pnl.cumsum()
        result[f'{period}/{horizon}/{name}'] = {
            'n':int(counts), 'win_pct':round(100*(frame>0).sum().sum()/counts,2),
            'avg_bp':round(10000*frame.sum().sum()/counts,2),
            'net':round(pnl.sum(),2), 'profitable_symbols':int((frame.sum()>0).sum()),
            'closed_dd_usd':round((eq.cummax().clip(lower=CAPITAL)-eq).max(),2),
            **marked_summary(marked[period,horizon,name], btc.index[windows[period]], pnl.sum())}
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--periods', nargs='+', choices=PERIODS, default=['design','validation'])
    parser.add_argument('--methods', nargs='+')
    parser.add_argument('--hours', nargs='+', type=int, default=[4,12,24])
    parser.add_argument('--stress', type=float, default=1.)
    parser.add_argument('--delay', type=int, default=1)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.folder, args.periods, args.methods, args.hours, args.stress, args.delay), indent=2))

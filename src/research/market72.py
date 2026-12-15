"""Closed-hour signals and independent-year replay. All timestamps UTC, all trades simulated."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .ranked_study import CAPITAL, COST, marked_changes, marked_summary

LOOKBACK = 336
HOLD = 72
NOTIONAL = CAPITAL / 12
HOUR_MS = 3_600_000
QUARTER_MS = HOUR_MS // 4
RESERVED = ('BTC','BCH','TRX','ETC','XLM','ATOM','UNI','AAVE','NEAR')


def signals(close, volume):
    """Time-by-contract arrays in a fixed order, BTC first. Output row t uses data through t."""
    p = pd.DataFrame(close, dtype=float)
    v = pd.DataFrame(volume, dtype=float)
    if (p.shape != v.shape or p.shape[1] < 2 or len(p) <= LOOKBACK
            or not np.isfinite(p).all().all() or not np.isfinite(v).all().all()
            or (p <= 0).any().any() or (v < 0).any().any()):
        raise ValueError('Invalid synchronized panel')
    log = np.log(p)
    votes = sum(np.sign(log.diff(h)) for h in (72, 168, LOOKBACK))
    score = votes.sum(axis=1, skipna=False).fillna(0)
    direction = np.sign(score)
    rel = log.sub(log.iloc[:, 0], axis=0)
    # The four hours being scored are excluded from the volatility estimate.
    sigma = 2*rel.diff().shift(4).rolling(32).std()
    z = rel.diff(4)/sigma.where(sigma > 0)
    median = v.shift().rolling(32).median()
    intensity = v/median.where(median > 0)
    move = p.pct_change(4, fill_method=None)
    daily_risk = log.diff().rolling(168).std()*np.sqrt(24)
    size = (.03/daily_risk.where(daily_risk > 0)).clip(upper=1).fillna(0)
    shock = (z.abs() >= 3) & (intensity >= 2) & (move.abs() >= .015)
    side = -np.sign(z)
    admitted = shock & side.eq(direction, axis=0) & (size > 0)
    admitted.iloc[:, 0] = False
    # The first eligible setup consumes its slot even when no user opens a trade.
    tradable = admitted.to_numpy().copy()
    blocked = np.zeros_like(tradable)
    for j in range(1, tradable.shape[1]):
        earliest = 0
        for i in np.flatnonzero(tradable[:, j]):
            if i < earliest:
                tradable[i, j] = False
                continue
            earliest = i + HOLD + 1
            blocked[i+1:earliest, j] = True
    targets = side.where(tradable, 0).to_numpy()*size.to_numpy()
    return dict(target=targets, admitted=admitted.to_numpy(), score=score.to_numpy(), size=size.to_numpy(),
                shock=shock.to_numpy(), blocked=blocked, z=z.to_numpy(),
                volume=intensity.to_numpy(), move=move.to_numpy(), risk=daily_risk.to_numpy())


def validate(panel, year, symbols):
    if (len(symbols) < 2 or symbols[0] != 'BTC' or len(set(symbols)) != len(symbols)
            or list(panel['symbols']) != [s+'USDT' for s in symbols]):
        raise ValueError('Symbol identity or column order mismatch')
    start = np.datetime64(f'{year}-01-01','ms')
    stop = np.datetime64('2026-12-14' if year == 2026 else f'{year+1}-01-01','ms')
    expected = np.arange(start,stop,np.timedelta64(15,'m'))
    if not np.array_equal(panel['times'],expected):
        raise ValueError('Incomplete 15-minute grid')
    for key in ('open','close','volume','carry'):
        data = panel[key]
        if data.shape != (len(expected),len(symbols)) or not np.isfinite(data).all():
            raise ValueError('Non-finite or misaligned '+key)
    if (panel['open'] <= 0).any():
        raise ValueError('Nonpositive fill')
    if (panel['close'] <= 0).any() or (panel['volume'] < 0).any():
        raise ValueError('Invalid price or volume')
    return pd.to_datetime(expected,utc=True)


def replay(panel, year, symbols, *, delay=1, multiplier=1., baseline=False):
    """One position per market. Exclude trades whose scheduled exit is beyond the sample."""
    if delay not in (1,2) or multiplier not in (1.,2.):
        raise ValueError('Unknown scenario')
    index = validate(panel, year, symbols)
    price, carry = panel['open'], panel['carry']
    signal = signals(panel['close'][3::4],panel['volume'].reshape(-1,4,len(symbols)).sum(axis=1))
    targets = signal['target']
    horizon = 24 if baseline else HOLD
    if baseline:
        targets = -np.sign(signal['z'])*signal['shock']
        targets = np.nan_to_num(targets)
        targets[:95] = 0  # first decision on Jan 5 at 00:00
        targets[:,0] = 0
        for j in range(1,len(symbols)):
            for i in np.flatnonzero(targets[:,j]):
                if targets[i,j]:
                    targets[i+1:i+1+horizon,j] = 0
    delta = np.zeros(len(price))
    exposure = np.zeros(len(price))
    margins = np.zeros(len(price))
    n_open = np.zeros(len(price))
    journal = []
    for col, symbol in enumerate(symbols[1:],1):
        times = 4*(np.flatnonzero(targets[:,col])+1)
        times = times[times+delay+4*horizon < len(price)]
        weight = np.zeros(len(price))
        weight[times] = targets[times//4-1,col]
        delta += marked_changes(pd.Series(price[:,col]),pd.Series(carry[:,col]),
                                pd.Series(weight),times,4*horizon,delay,multiplier,NOTIONAL)
        for t in times:
            a = t+delay
            b = a + 4*horizon
            q = NOTIONAL*weight[t]/price[a,col]
            fee = abs(q)*(price[a,col]+price[b,col])*COST*multiplier
            gross = q*(price[b,col]-price[a,col])
            funding = -q*(carry[b,col]-carry[a,col])
            margins[a:b] += abs(q)*price[a,col]
            exposure[a:b] += abs(q)*price[a:b,col]
            n_open[a:b] += 1
            journal.append(dict(decision=index[t], entry=index[a], exit=index[b], symbol=symbol,
                                notional=q*price[a,col], gross=gross, fees=fee, funding=funding,
                                net=gross+funding-fee))
    if not journal:
        raise ValueError('No opportunities in the selected year')
    trades = pd.DataFrame(journal).sort_values(['decision','symbol'])
    net = trades.net.sum()
    equity = CAPITAL+np.cumsum(delta)
    days = trades.groupby(trades.decision.dt.date).net.sum()
    by_asset = trades.groupby('symbol').net.sum()
    summary = dict(trades=len(trades), wins=int((trades.net>0).sum()),
                   win_pct=round(float((trades.net>0).mean()*100),2),
                   **{key:round(float(trades[key].sum()),2) for key in ('net','gross','fees','funding')},
                   positive_symbols=int((by_asset>0).sum()), signal_days=len(days),
                   max_open=int(n_open.max()), minimum_equity=round(float(equity.min()),2),
                   max_exposure=round(float(exposure.max()),2),
                   min_equity_less_margin=round(float((equity-margins).min()),2),
                   excluding_best_three_days=round(float(net-days.nlargest(3).sum()),2),
                   **marked_summary(delta,index,net))
    return summary, trades


def study(folder, years, reserved=False, journal=None):
    from .signal_audit import SYMBOLS
    result = {}
    for year in years:
        symbols = RESERVED if reserved else tuple(s[:-4] for s in SYMBOLS if year>=2024 or s!='SUIUSDT')
        file = folder/f'public-{year}.npz'
        with np.load(file, allow_pickle=False) as archive:
            panel = dict(archive)
        info = result[str(year)] = dict(symbols=list(symbols),sha256=hashlib.sha256(file.read_bytes()).hexdigest())
        for label,delay,mult in [('standard',1,1.),('stress',2,2.)]:
            for baseline in (False,True):
                key = ('prior_' if baseline else '')+label
                info[key],trades = replay(panel,year,symbols,delay=delay,multiplier=mult,baseline=baseline)
                if journal and key=='standard':
                    journal.mkdir(parents=True,exist_ok=True)
                    trades.to_csv(journal/f'{"other" if reserved else "main"}-{year}.csv',index=False)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--reserved', action='store_true')
    parser.add_argument('--years', type=int, nargs='+')
    parser.add_argument('--journal', type=Path)
    args = parser.parse_args()
    years = args.years or range(2023 if args.reserved else 2021,2027)
    print(json.dumps(study(args.folder,years,args.reserved,args.journal),allow_nan=False,indent=2))

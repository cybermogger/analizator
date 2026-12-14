"""Cross-margin stress experiments on weekly BTC/ETH positions, offline only."""
import argparse
from dataclasses import asdict, dataclass
from itertools import product
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .daily_history import archive, MONTHS, SYMBOLS
from .daily_trend import SIDE_COST
from .monthly_portfolio import inputs
from .monthly_regime import CANDIDATE, plans


@dataclass(frozen=True)
class Rule:
    sizing: str
    gross: float   # cap on total absolute notional/equity at rebalance
    loss: float
    take: float
    trail: float = 1.


BASE = Rule('original', 1.5, .075, .11)


def rules():
    grid = [BASE] + [Rule(style, gross, loss, take, trail)
        for style, gross, loss, (take, trail) in product(
            ('original', 'vol', 'normalized', 'normalized_vol'),
            (1.5, 2, 3, 4, 5, 6, 8, 10, 12),
            (.10, .20, .35, 1.),
            ((.2, 1.), (.35, 1.), (.5, 1.), (1., 1.), (np.inf, 1.),
             (np.inf, .10), (np.inf, .20)))]
    return grid + [Rule(style, gross, loss, take)
        for style, gross, loss, take in product(
            ('original', 'vol', 'normalized_vol', 'cautious', 'relative', 'strong'),
            (3, 4, 5, 6, 8, 10), (.075, .125, .15, .175, .25),
            (.22, .30, .40, .60, np.inf))]


def extremes(folder, prices):
    """High and low of each 8h contract candle. Final timestamp is close only."""
    highs, lows = [], []
    for symbol in SYMBOLS:
        bars = pd.concat([pd.read_csv(archive(folder, symbol, m, '8h'), header=None,
                                     usecols=[0, 1, 2, 3])
                          for m in MONTHS if m >= '2021-01'])
        bars = bars[pd.to_numeric(bars[0], errors='coerce').notna()].astype(float)
        idx = pd.to_datetime(bars[0].astype('int64'), unit='ms', utc=True)
        if not pd.DatetimeIndex(idx).equals(prices.index[:-1]):
            raise ValueError('Candle alignment')
        np.testing.assert_allclose(bars[1], prices[symbol].iloc[:-1], atol=1e-8, rtol=0)
        if not np.isfinite(bars.values).all() or (bars[3] <= 0).any() or (
                (bars[3] > bars[1]) | (bars[1] > bars[2])).any():
            raise ValueError('Invalid candle')
        highs.append(bars[2].to_numpy())
        lows.append(bars[3].to_numpy())
    return np.column_stack(highs), np.column_stack(lows)


def styles(daily, stamps):
    labels, targets, _, _ = plans(daily, stamps)
    signal = targets[labels.index(CANDIDATE)] / 1.5
    vol = np.log(daily.shift()).diff().rolling(21).std().reindex(stamps, method='ffill')
    scale = np.minimum(1., .025 / np.maximum(vol.to_numpy(), 1e-8))
    # Limit the boost on weak single-asset signals.
    normalized = signal / np.maximum(.5, np.abs(signal).sum(axis=1, keepdims=True))
    slow = np.log(daily.shift()).diff().rolling(56).std().reindex(stamps, method='ffill')
    cautious = np.minimum(1., .018/np.maximum(slow.to_numpy(), vol.to_numpy()).clip(min=1e-8))
    ratio = np.minimum(1., slow.to_numpy()/np.maximum(vol.to_numpy(),1e-8))
    return {'original': signal, 'vol': signal*scale, 'normalized': normalized,
            'normalized_vol': normalized*scale, 'cautious': signal*cautious,
            'relative': signal*ratio, 'strong': signal*np.sqrt(2*np.abs(signal))}


def replay(prices, rates, high, low, signals, configs, bounds, stress=1., delay=0, reserve=.01,
           trace=None, *, open_end=False, inventory=None):
    """Vectorize across separate $1000 months and rules. Each row starts flat.

    Breach proxy assumes simultaneous adverse extremes and full loss of collateral
    at the reserve barrier. This is not an exchange mark-price liquidation engine.
    The stress drawdown orders favorable extremes before adverse ones within bars.

    With open_end, mark one unfinished period at its last available opening
    print. Keep any positions and return their units and pause/failure flags
    alongside the usual statistics. A period can start at that very print.
    Optional inventory records post-trade holdings for open-month accounting.
    """
    if not prices.index.equals(rates.index) or not rates.columns.equals(prices.columns):
        raise ValueError('Unaligned rates')
    px, carry = prices.to_numpy(), rates.to_numpy()
    idx = prices.index.get_indexer(bounds)
    if open_end and len(idx) != 2:
        raise ValueError('Only one open period can be marked')
    if inventory is not None and not open_end:
        raise ValueError('Inventory requires one open period')
    if (idx < 0).any() or (np.diff(idx) < (0 if open_end else 1)).any() or not np.isfinite(carry).all():
        raise ValueError('Invalid dates or funding')
    if not prices.index.equals(pd.date_range(prices.index[0], prices.index[-1], freq='8h')):
        raise ValueError('Missing bar')
    if delay not in (0, 1):
        raise ValueError('Invalid execution delay')
    start, end = idx[:-1], idx[1:]
    gross, loss, take, trail = np.array([(c.gross, c.loss, c.take, c.trail) for c in configs]).T
    kind = list(signals)
    mapping = np.array([kind.index(c.sizing) for c in configs])
    weights = np.stack([signals[k] for k in kind], axis=1)
    if not np.isfinite(weights).all() or (np.abs(weights).sum(axis=2) > 1+1e-10).any():
        raise ValueError('Bad position sizes')
    monday = np.asarray((prices.index.weekday == 0) & (prices.index.hour == 0))
    equity = np.full((len(start), len(configs)), 1000.)
    position = np.zeros((*equity.shape, 2))
    peak, high_water = equity.copy(), equity.copy()
    dd, envelope, fees, max_size = (np.zeros_like(equity) for _ in range(4))
    paused, failed = (np.zeros_like(equity, dtype=bool) for _ in range(2))
    for step in range(int((end-start).max())+1):
        i = np.minimum(start+step, end)
        price = px[i, None, :]
        if step:
            # At the opening settlement, pay funding on the carried position only.
            previous = px[i-1, None, :]
            hi, lo = high[i-1, None, :], low[i-1, None, :]
            down = np.where(position >= 0, lo, hi)
            up = np.where(position >= 0, hi, lo)
            trough = equity + (position*(down-previous)).sum(axis=2)
            top = equity+(position*(up-previous)).sum(axis=2)
            high_water = np.maximum(high_water, top)
            equity += (position*(price-previous-price*carry[i, None, :])).sum(axis=2)
            failed |= (trough <= reserve*(np.abs(position)*down).sum(axis=2))
            failed |= (equity <= reserve*(np.abs(position)*price).sum(axis=2))
            envelope = np.maximum(envelope, 1-trough/high_water)
            position[failed] = 0.
            equity[failed] = 0.
        closing = (i == end) & (not open_end)
        scheduled = monday[i-delay] & (step >= delay) & ~closing
        if scheduled.any():
            selection = weights[i[scheduled]-delay][:, mapping, :]
            desired = position.copy()
            desired[scheduled] = selection * gross[None,:,None] * equity[scheduled,:,None] / price[scheduled]
        else:
            desired = position.copy()
        desired[paused | closing[:, None]] = 0.
        fee = (np.abs(desired-position)*price).sum(axis=2)*SIDE_COST*stress
        fees += fee
        equity -= fee
        position = desired
        failed |= equity <= 0
        equity[failed] = 0.
        position[failed] = 0.
        if scheduled.any():
            size = (np.abs(position[scheduled])*price[scheduled]).sum(axis=2)
            max_size[scheduled] = np.maximum(max_size[scheduled],
                size/np.maximum(1e-10, equity[scheduled]+fee[scheduled]))
        peak = np.maximum(peak, equity)
        high_water = np.maximum(high_water, equity)
        dd = np.maximum(dd, 1-equity/peak)
        envelope = np.maximum(envelope, 1-equity/high_water)
        # Triggers observed now are executed at the *next* opening print.
        paused |= failed | (equity <= 1000*(1-loss)) | (equity >= 1000*(1+take))
        paused |= (peak >= 1150) & (equity <= peak*(1-trail))
        if trace is not None:
            trace.append(np.stack([equity, top if step else equity,
                                  np.maximum(trough,0.) if step else equity],axis=2))
        if inventory is not None:
            inventory.append((price[0, 0], carry[i[0]], position[0].copy(), failed[0].copy()))
    rows = np.stack([equity-1000, dd*100, fees, np.minimum(1., envelope)*100, failed, max_size], axis=2)
    if open_end:
        return rows, position[0], paused[0], failed[0]
    return rows


def growth(rows):
    returns = rows[:,:,0]/1000
    return np.expm1(np.mean(np.log1p(np.maximum(returns, -.999999999)), axis=0))


def pick(rows, limit=.60):
    # Rank by geometric monthly growth under stress, excluding ruined portfolios.
    eligible = (rows[:,:,4].max(axis=0) == 0) & (rows[:,:,3].max(axis=0) <= limit*100)
    if not eligible.any():
        raise ValueError('No eligible rule')
    return int(np.argmax(np.where(eligible, growth(rows), -np.inf)))


def describe(rows):
    net = rows[:,0]
    return dict(mean=float(net.mean()), median=float(np.median(net)),
                positive=int((net>0).sum()), losses=int((net<0).sum()),
                above_20=int((net>=200).sum()), best=float(net.max()), worst=float(net.min()),
                dd=float(rows[:,1].max()), envelope=float(rows[:,3].max()),
                breaches=int(rows[:,4].sum()), max_gross=float(rows[:,5].max()),
                compound_pct=float((np.prod(1+net/1000)-1)*100),
                geometric_pct=float(100*growth(rows[:,None])[0]) if net.min()>-1000 else -100.)


def encode(c):
    obj = asdict(c)
    if np.isinf(c.take):
        obj['take'] = None
    return obj


def combine(trace, rows, fraction):
    """Two separately collateralized books, with no transfers during the month."""
    blended = (1-fraction)*rows[:,0]+fraction*rows[:,1]
    curve = np.array(trace)
    equity, top, bottom = ((1-fraction)*curve[:,:,0]+fraction*curve[:,:,1]).transpose(2,0,1)
    peak = np.maximum.accumulate(np.maximum(1000.,equity),axis=0)
    outer = np.maximum.accumulate(np.maximum(peak,top),axis=0)
    blended[:,1] = 100*(1-equity/peak).max(axis=0)
    blended[:,3] = 100*(1-np.minimum(equity,bottom)/outer).max(axis=0)
    blended[:,4] = np.min(rows[:,:,4],axis=1)
    # Upper bound on gross leverage with shifting capital weights.
    blended[:,5] = np.max(rows[:,:,5],axis=1)
    return blended


def train_split(history):
    """Choose one split using only full calendar years preceding the evaluation."""
    if not len(history) or len(history)%12:
        raise ValueError('Expected complete years')
    best = (-np.inf, 0, 0.)
    for frac in (.15, .25, .35, .50):
        pnl = history[:,:,0]*frac + history[:,:1,0]*(1-frac)
        if (pnl <= -1000).any():
            raise ValueError('Invalid base return')
        logs = np.log1p(pnl/1000)
        annual = logs.reshape(-1,12,len(logs.T)).sum(axis=1)
        ok = (annual.min(axis=0)>0) & (pnl.min(axis=0)>-400)
        scores = np.where(ok, logs.mean(axis=0), -np.inf)
        j = int(scores.argmax())
        if scores[j]>best[0]:
            best = (scores[j], j, frac)
    return best[1:]


def study(folder, december, out):
    daily, prices, rates = inputs(folder, december)
    if tuple(prices.columns) != SYMBOLS:
        raise ValueError('Unexpected symbol order')
    bounds = pd.date_range('2021-01-01', '2026-12-01', freq='MS', tz='UTC')
    high, low = extremes(folder, prices)
    signals = styles(daily, prices.index)
    grid = rules()
    def run(configs, stress=1., delay=0, trace=None):
        return replay(prices, rates, high, low, signals, configs, bounds, stress, delay, trace=trace)
    normal, stressed = run(grid), run(grid, 2.)
    recent = np.arange(36,len(normal))
    fixed = pick(stressed[:36])
    walk = np.arange(12,len(normal))
    rolling = np.array([pick(stressed[:i]) for i in walk])
    annual = np.stack([np.prod(1+stressed[j:j+12,:,0]/1000,axis=0) for j in (0,12,24)])
    valid = (annual.min(axis=0)>1) & (stressed[:,:,4].max(axis=0)==0) & (normal[:,:,4].max(axis=0)==0)
    mean = normal[recent,:,0].mean(axis=0)
    choices = dict(base=0, fixed=fixed, raw=int(mean.argmax()))
    choices['split_prior'], prior_fraction = train_split(stressed[:36])
    choices['record'] = int(normal[recent,:,0].max(axis=0).argmax())
    intact = (stressed[:,:,4].max(axis=0)==0) & (normal[:,:,4].max(axis=0)==0)
    choices['survivor'] = int(np.argmax(np.where(intact, mean, -np.inf)))
    choices['geometric'] = pick(stressed[recent], .60)
    choices['median'] = int(np.argmax(np.where(intact,np.median(normal[recent,:,0],axis=0),-np.inf)))
    for frac in (.15,.25,.35,.50):
        blend = stressed[:,:,0]*frac + stressed[:, :1,0]*(1-frac)
        yearly = np.stack([np.prod(1+blend[j:j+12]/1000,axis=0) for j in (0,12,24)])
        ok = (yearly.min(axis=0)>1) & (blend.min(axis=0)>-400)
        if ok.any():
            choices[f'sleeve{int(frac*100)}'] = int(np.argmax(np.where(ok,
                np.mean(np.log1p(blend[recent]/1000),axis=0),-np.inf)))
    for limit in (40,60,100):
        good = valid & (np.maximum(stressed[:,:,3],normal[:,:,3]).max(axis=0)<=limit)
        if good.any() and int(np.argmax(np.where(good,mean,-np.inf))) not in choices.values():
            choices[f'cap{limit}'] = int(np.argmax(np.where(good,mean,-np.inf)))
    columns = ['net','drawdown','fees','intrabar_stress','breach','max_gross']
    report = dict(grid_count=len(grid), fee_side=SIDE_COST, methods={}, rolling_rules=[],
                  reserve_proxy=.01, period='Jan 2024 to Nov 2026', monthly_initial=1000)
    delayed = run([grid[j] for j in choices.values()], 2., 1)
    table = {'month':bounds[:-1].strftime('%Y-%m')}
    for k,(name,j) in enumerate(choices.items()):
        r = normal[:,j]
        s, d = stressed[:,j], delayed[:,k]
        extra = {}
        if name.startswith('sleeve') or name == 'split_prior':
            frac = prior_fraction if name == 'split_prior' else int(name[6:])/100
            extra = dict(aggressive_fraction=frac, remainder='base',
                         aggressive_breaches=int(r[recent,4].sum()),
                         aggressive_breaches_all=int(r[:,4].sum()))
            def split(stress, delay):
                trace = []
                data = run([BASE,grid[j]],stress,delay,trace)
                return combine(trace,data,frac)
            r, s, d = split(1,0), split(2,0), split(2,1)
        info = dict(rule=encode(grid[j]), **extra, recent=describe(r[recent]),
                    double=describe(s[recent]), delay_double=describe(d[recent]),
                    all_months=describe(r),
                    annual={str(y):describe(r[bounds[:-1].year==y]) for y in range(2021,2027)})
        report['methods'][name] = info
        for c,label in enumerate(columns):
            table[name+'_'+label] = r[:,c]
        table[name+'_double'] = s[:,0]
        table[name+'_delay_double'] = d[:,0]
        print(name,j,grid[j],*(round(info['recent'][v],2) for v in (
            'mean','median','best','worst','dd','envelope','losses','breaches')),
            'early',*[round(info['annual'][str(y)]['compound_pct'],1) for y in range(2021,2024)],
            'delay',round(info['delay_double']['mean'],2),flush=True)
    report['rolling_rules'] = dict(zip(bounds[walk].strftime('%Y-%m'),[encode(grid[j]) for j in rolling]))
    subset, loc = np.unique(rolling, return_inverse=True)
    delayed_walk = run([grid[j] for j in subset], 2., 1)[walk,loc]
    results = normal[walk,rolling]
    report['rolling'] = dict(recent=describe(results[24:]), double=describe(stressed[walk,rolling][24:]),
        delay_double=describe(delayed_walk[24:]),
        annual={str(y):describe(results[bounds[walk].year==y]) for y in range(2022,2027)})
    table = pd.DataFrame(table)
    for c,label in enumerate(columns):
        table.loc[walk,'rolling_'+label] = results[:,c]
    table.loc[walk,'rolling_double'] = stressed[walk,rolling,0]
    table.loc[walk,'rolling_delay_double'] = delayed_walk[:,0]
    print('rolling', report['rolling']['recent'])
    out.write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
    table.to_csv(out.with_suffix('.csv'),index=False,float_format='%.8f')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('folder','december','output'):
        parser.add_argument(key,type=Path)
    args = parser.parse_args()
    study(args.folder,args.december,args.output)

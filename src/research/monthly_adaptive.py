"""Offline dynamic allocation between separately collateralized BTC/ETH books."""
import argparse
from dataclasses import dataclass, asdict
from itertools import product
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .daily_history import SYMBOLS
from .daily_trend import SIDE_COST
from .monthly_portfolio import inputs
from .monthly_upside import BASE, Rule, styles, extremes, replay, describe, encode


PRIOR = Rule('normalized_vol', 10., 1., .35)
START = 36  # Jan 2024. December 2023 is embargoed from parameter selection.


@dataclass(frozen=True)
class Allocation:
    measure: str
    months: int
    floor: float
    ceiling: float


OLD = Allocation('constant', 0, .25, .25)
OFFSETS = (1, 7, 14, 21)


def vol_label(window, power):
    return {(21,1):'normalized_vol', (56,2):'slow_vol'}.get((window,power), f'vol{window}_{power}')


def signals(daily, stamps):
    result = styles(daily, stamps)
    past = np.log(daily.shift()).diff()
    for window in (21,42,56,84):
        vol = past.rolling(window).std().reindex(stamps, method='ffill').to_numpy()
        for power in (1,2):
            result[vol_label(window,power)] = result['normalized'] * np.minimum(1.,.025/np.maximum(vol,1e-8))**power
    return result


def grid():
    configs = [PRIOR] + [Rule(style, size, loss, take)
        for style, size, (loss, take) in product(
            ('normalized_vol', 'normalized', 'slow_vol'),
            (6., 8., 10., 12., 15., 20.),
            ((.35,.50), (1.,.35), (1.,.50), (1.,1.), (1.,np.inf)))]
    configs.extend(Rule(vol_label(n,p), gross, 1., cap)
                   for n,p,gross,cap in product((21,42,56,84),(1,2),(4.,6.,8.,10.,12.),
                                                (.35,.5,1.,np.inf)))
    allocations = [OLD, Allocation('constant',0,.5,.5)] + [Allocation(metric, lookback, low, high)
        for metric, lookback, low, high in product(
            ('consistency', 'wins'), (3, 4, 6, 9, 12), (.10,.25), (.40,.50,.65,.75,.90))]
    return list(dict.fromkeys(configs)), allocations


def weights(net, policy):
    """Observe the base on paper, including all its fees and funding, even at low weight."""
    if not 0 <= policy.floor <= policy.ceiling < 1:
        raise ValueError('Bad allocation')
    if policy.measure == 'constant':
        return np.full(len(net), policy.floor)
    if policy.months < 2:
        raise ValueError('Invalid window')
    # For Jan, include at most the November return. No boundary-price leakage.
    observed = pd.Series(net, dtype=float).shift(2)
    window = observed.rolling(policy.months)
    if policy.measure == 'consistency':
        score = window.mean()/window.std().clip(lower=1.e-8)
    elif policy.measure == 'wins':
        wins = observed.gt(0).where(observed.notna()).astype(float)
        score = (wins.rolling(policy.months).mean()-.5)*3.
    else:
        raise ValueError('Unknown measure')
    scale = score.clip(0.,1.).fillna(0.).to_numpy()
    return policy.floor + (policy.ceiling-policy.floor)*scale


def blend(panel, policies):
    """Shape [month, allocation, aggressive rule]. Column zero is the base book."""
    fraction = np.column_stack([weights(panel[:,0,0], p) for p in policies])
    pnl = panel[:,:,0]
    return pnl[:,0,None,None] + fraction[:,:,None]*(pnl[:,None,1:]-pnl[:,0,None,None])


def choose(normal, double, budgets=(250,400,500,700)):
    """Select on 2021 through Nov 2023 ONLY. Require positive compounded years/YTD."""
    if normal.shape != double.shape or len(normal) != START-1:
        raise ValueError('Incorrect calibration range')
    acceptable = np.ones(normal.shape[1:], bool)
    for pnl in (normal, double):
        if not np.isfinite(pnl).all() or (pnl <= -1000).any():
            raise ValueError('Invalid training PnL')
        for i in range(0,len(pnl),12):
            acceptable &= np.log1p(pnl[i:i+12]/1000).sum(axis=0) > 0
    worst = np.minimum(normal.min(axis=0),double.min(axis=0))
    score = np.log1p(double/1000).mean(axis=0)
    picks = {}
    for budget in budgets:
        valid = acceptable & (worst >= -budget)
        if valid.any():
            pos = np.argmax(np.where(valid,score,-np.inf))
            picks['prior_'+str(budget)] = tuple(map(int,np.unravel_index(pos,score.shape)))
    return picks


def combine(trace, rows, fraction):
    """Sum account equity at every mark, not individual account drawdowns."""
    if len(fraction) != len(rows) or not np.all((fraction >= 0) & (fraction < 1)):
        raise ValueError('Bad fractions')
    f = fraction[:,None]
    data = np.asarray(trace)
    path = data[:,:,0]*(1-f)+data[:,:,1]*f
    equity, top, bottom = path.transpose(2,0,1)
    peak = np.maximum.accumulate(np.maximum(1000.,equity),axis=0)
    outer = np.maximum.accumulate(np.maximum(peak,top),axis=0)
    combined = rows[:,0]*(1-f) + rows[:,1]*f
    combined[:,1] = (1-equity/peak).max(axis=0)*100
    combined[:,3] = (1-np.minimum(equity,bottom)/outer).max(axis=0)*100
    combined[:,4] = equity[-1]<=0
    # Maximum per-book target. This is not a combined portfolio leverage.
    combined[:,5] = np.maximum(rows[:,0,5], np.where(fraction>0,rows[:,1,5],0.))
    np.testing.assert_allclose(equity[-1],1000+combined[:,0],atol=1.e-7,rtol=0.)
    return combined


def metrics(rows):
    result = describe(rows)
    net = rows[:,0]
    nav = np.r_[1., np.cumprod(1+net/1000)]
    result.update(total=float(net.sum()), positive_10=int((net>=100).sum()),
                  mean_without_best=float((net.sum()-net.max())/(len(net)-1)),
                  month_end_dd=float(100*(1-nav/np.maximum.accumulate(nav)).max()))
    result['max_book_target'] = result.pop('max_gross')
    return result


def continuous(trace, fraction):
    """Reinvest month-end balances; preserve the running peak through every reset."""
    data = np.asarray(trace)
    nav = (data[:,:,0,0]*(1-fraction) + data[:,:,1,0]*fraction).T
    scale = np.cumprod(np.r_[1.,nav[:-1,-1]/1000])
    path = np.r_[1000.,(nav*scale[:,None]).ravel()]
    return float(100*(1-path/np.maximum.accumulate(path)).max())


def diagnostics(panels):
    """Deliberately retrospective comparisons, never used in choose()."""
    pnl = panels[0]
    profitable = np.ones(pnl.shape[1:],bool)
    for x in panels[:2]:
        for start in (0,12,24):
            profitable &= np.log1p(x[start:start+12]/1000).sum(axis=0)>0
    weakest = np.minimum.reduce([np.log1p(x[START:]/1000).mean(axis=0) for x in panels])
    worst = np.minimum.reduce([x.min(axis=0) for x in panels])
    recent = pnl[START:].mean(axis=0)
    groups = {
        'hindsight': (np.ones_like(profitable), recent),
        'record': (np.ones_like(profitable), pnl[START:].max(axis=0)),
        'positive_years': (profitable, recent),
        'screened': (profitable & (weakest>0) & (pnl.min(axis=0)>=-500), recent),
        'screened_strict': (profitable & (weakest>0) & (worst>=-400), recent),
        'maximin': (profitable, weakest)}
    result = {}
    for name,(ok,score) in groups.items():
        if ok.any():
            idx = np.unravel_index(np.argmax(np.where(ok,score,-np.inf)),score.shape)
            result[name] = tuple(map(int,idx))
    return result


def study(folder, december, out):
    daily, prices, rates = inputs(folder, december)
    if tuple(prices.columns) != SYMBOLS:
        raise ValueError('Unexpected symbol order')
    high, low = extremes(folder,prices)
    sig = signals(daily,prices.index)
    configs, policies = grid()
    bounds = pd.date_range('2021-01-01','2026-12-01',freq='MS',tz='UTC')
    def simulate(rules, dates=bounds, stress=1., delay=0, trace=None):
        return replay(prices,rates,high,low,sig,rules,dates,stress,delay,trace=trace)
    normal, double = [simulate([BASE]+configs,stress=cost) for cost in (1.,2.)]
    net, stressed = blend(normal,policies), blend(double,policies)
    selected = {'benchmark':(0,0)}
    for cap in (.50,.65,.75,.90):
        subset = [k for k,q in enumerate(policies) if q.ceiling <= cap]
        # Isolate the allocation effect: keep both original signal and exit rules.
        pair = choose(net[:START-1,subset,:1],stressed[:START-1,subset,:1],(400,500))
        for label,(idx,_) in pair.items():
            if (subset[idx],0) not in selected.values():
                selected[f'alloc_{int(100*cap)}_{label}'] = (subset[idx],0)
    selected['slow_half'] = (1, configs.index(Rule('slow_vol',10.,.35,.50)))
    for label,idx in choose(net[:START-1],stressed[:START-1]).items():
        if idx not in selected.values():
            selected[label] = idx
    # Each shifted calendar ends one month earlier, including the zero-day control.
    shifted = {0:net[:-1]}
    for days in OFFSETS:
        shifted[days] = blend(simulate([BASE]+configs,bounds[:-1]+pd.Timedelta(days=days)),policies)
    lagged = blend(simulate([BASE]+configs,stress=2.,delay=1),policies)
    retro = diagnostics([net,stressed,lagged]+[shifted[x] for x in OFFSETS])
    selected.update(retro)
    book = {'rules':len(configs),'policies':len(policies),'strategies':len(configs)*len(policies),
            'fee_side':SIDE_COST, 'training':'2021-01..2023-11', 'test':'2024-01..2026-11',
            'note':'Known history. Prior picks maximize stressed log growth. Hindsight maximizes recent arithmetic mean.',
            'methods':{}}
    table = {'month':bounds[:-1].strftime('%Y-%m')}
    for name,(i,j) in selected.items():
        policy, rule = policies[i], configs[j]
        info = dict(policy=asdict(policy),rule=encode(rule),uses_recent_for_selection=name in retro)
        info['start_shift_days'] = {}
        for days, data in shifted.items():
            pnl = data[START:,i,j]
            info['start_shift_days'][str(days)] = dict(mean=float(pnl.mean()),worst=float(pnl.min()),
                losses=int((pnl<0).sum()),count=len(pnl), geometric_pct=float(100*np.expm1(np.log1p(pnl/1000).mean())))
        for scenario,cost,delay in [('normal',1.,0),('double',2.,0),('delayed',2.,1)]:
            trace = []
            rows = simulate([BASE,rule],stress=cost,delay=delay,trace=trace)
            frac = weights(rows[:,0,0],policy)
            combined = combine(trace,rows,frac)
            expected = {'normal':net,'double':stressed,'delayed':lagged}[scenario][:,i,j]
            np.testing.assert_allclose(combined[:,0],expected,atol=1.e-7,rtol=0.)
            info[scenario] = metrics(combined[START:])
            info[scenario]['continuous_dd'] = continuous(np.asarray(trace)[:,START:],frac[START:])
            table[name+'_'+scenario] = combined[:,0]
            if scenario=='normal':
                info['annual'] = {str(y):metrics(combined[bounds[:-1].year==y]) for y in range(2021,2027)}
                info['all'] = metrics(combined)
                info['all']['continuous_dd'] = continuous(trace,frac)
                info['average_allocation'] = float(frac[START:].mean())
                wiped = (rows[:,1,4]>0)&(frac>0)
                info['lost_aggressive'] = list(bounds[:-1][wiped].strftime('%Y-%m'))
                table[name+'_fraction'] = frac
                table[name+'_dd'] = combined[:,1]
                table[name+'_stress_dd'] = combined[:,3]
                table[name+'_cost'] = combined[:,2]
                table[name+'_breach'] = wiped
                table[name+'_base_contribution'] = rows[:,0,0]*(1-frac)
                table[name+'_risk_contribution'] = rows[:,1,0]*frac
        book['methods'][name] = info
        print(name,policy,rule,*(round(info['normal'][key],1) for key in
            ('mean','median','worst','best','losses','dd','envelope')),
            'delay',round(info['delayed']['mean'],1),'years',
            *(round(info['annual'][str(y)]['compound_pct'],1) for y in range(2021,2024)),flush=True)
    out.write_text(json.dumps(book,indent=2,allow_nan=False),encoding='utf-8')
    pd.DataFrame(table).to_csv(out.with_suffix('.csv'),index=False,float_format='%.8f')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('folder','december','output'):
        parser.add_argument(key,type=Path)
    args = parser.parse_args()
    study(args.folder,args.december,args.output)

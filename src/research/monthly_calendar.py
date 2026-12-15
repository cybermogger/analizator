"""Compare monthly risk allocations on all 28 common start days. Offline only."""
import argparse
import json
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pandas as pd

from .daily_history import SYMBOLS
from .daily_trend import SIDE_COST
from .monthly_adaptive import Allocation, OLD, PRIOR, START, metrics, signals, weights
from .monthly_portfolio import inputs
from .monthly_upside import BASE, Rule, encode, replay, extremes


# Floor and ceiling refer to the fraction of a sleeve in its own risk account.
# All remaining funds use BASE. No transfers during a holding period.
NINE = Allocation('wins', 9, .1, .9)
FOUR = Allocation('wins', 4, .1, .9)
RULES = {
    'base': BASE,
    'old10': PRIOR,
    'capped8': Rule('normalized_vol', 8., 1., .35),
    'long7': Rule('vol84_2', 7., 1., np.inf),
    'long8': Rule('vol84_2', 8., 1., np.inf),
    'slow10': Rule('slow_vol', 10., .35, .50),
}
PORTFOLIOS = {
    'static': [('old10', 1., OLD)],
    'previous': [('old10', 1., NINE)],
    'dual': [('capped8', .30, NINE), ('long7', .70, FOUR)],
    'balanced': [('capped8', .30, NINE), ('long8', .40, FOUR),
                 ('slow10', .30, Allocation('constant', 0, .50, .50))],
}
SCENARIOS = {'standard': (1., 0), 'double': (2., 0), 'delayed': (2., 1)}


def cautious_rules():
    """Same Balanced allocations, exits and signals, with smaller weekly orders.

    The cap applies before fees when sizing each collateral account. Effective
    leverage can grow above the target as prices move between decisions.
    Keep the original study's rule table and portfolio checksum unchanged.
    """
    return {tag: replace(rule, gross=min(rule.gross, 2.)) for tag, rule in RULES.items()}


ADAPTIVE_CAP = 3.
ADAPTIVE_DAILY_VOL = .03
ADAPTIVE_DAYS = 21


def adaptive_rules():
    return {tag: replace(rule, gross=min(rule.gross, ADAPTIVE_CAP)) for tag, rule in RULES.items()}


def adaptive_signals(daily, stamps, targets):
    """Scale each non-BASE Balanced sleeve using its own BTC/ETH covariance.

    The Monday forecast uses 21 daily log returns ending at Sunday's open.
    No intraperiod rescaling. Replay applies the weekly cap, costs and exits.
    """
    returns = np.log(daily.loc[:, list(SYMBOLS)].shift()).diff()
    rolling = returns.rolling(ADAPTIVE_DAYS).cov()
    covariance = np.stack([rolling.xs(symbol, level=1).reindex(stamps, method='ffill').to_numpy()
                           for symbol in SYMBOLS], axis=1)
    if not np.isfinite(covariance).all():
        raise ValueError('Insufficient covariance history')
    adjusted = dict(targets)
    for tag, _, _ in PORTFOLIOS['balanced']:
        key = RULES[tag].sizing
        weights = targets[key]
        variance = np.einsum('ti,tij,tj->t', weights, covariance, weights)
        sigma = ADAPTIVE_CAP * np.sqrt(np.maximum(0., variance))
        scale = np.minimum(1., ADAPTIVE_DAILY_VOL / np.maximum(sigma, 1e-10))
        adjusted[key] = weights * scale[:, None]
    return adjusted


def allocations(net, components):
    """Lagged shadow BASE results determine the risky fractions of starting cash."""
    if not np.isclose(sum(weight for _, weight, _ in components), 1., rtol=0, atol=1e-12):
        raise ValueError('Invalid portfolio total')
    cash = np.zeros((len(net),len(RULES)))
    for tag, weight, policy in components:
        if tag == 'base' or weight < 0:
            raise ValueError('Invalid sleeve')
        cash[:,list(RULES).index(tag)] += weight * weights(net, policy)
    cash[:,0] = 1.-cash[:,1:].sum(axis=1)
    if not np.isfinite(cash).all() or cash.min() < 0:
        raise ValueError('Invalid allocation')
    return cash


def portfolio(trace, rows, cash):
    """Aggregate simultaneous equity marks. Collateral never crosses accounts."""
    path = np.einsum('tmkc,mk->tmc',trace,cash)
    equity, high, low = path.transpose(2,1,0)
    peak = np.maximum.accumulate(np.maximum(1000.,equity),axis=1)
    outer = np.maximum.accumulate(np.maximum(peak,high),axis=1)
    combined = np.einsum('mkc,mk->mc',rows,cash)
    combined[:,1] = 100*(1-equity/peak).max(axis=1)
    combined[:,3] = 100*(1-np.minimum(equity,low)/outer).max(axis=1)
    combined[:,4] = equity[:,-1] <= 0
    combined[:,5] = np.where(cash>0,rows[:,:,5],0.).max(axis=1)
    np.testing.assert_allclose(1000.+combined[:,0],equity[:,-1],atol=1.e-7,rtol=0.)
    wipes = ((rows[:,:,4]>0)&(cash>0)).sum(axis=1)
    return combined, equity, wipes


def continuous_dd(curves):
    """Roll closing balances forward, retaining the running high across months."""
    factor = np.cumprod(np.r_[1.,curves[:-1,-1]/1000.])
    nav = np.r_[1000.,(factor[:,None]*curves).ravel()]
    return float(100*(1-nav/np.maximum.accumulate(nav)).max())


def summary(data, period):
    values, curves, wipes = (part[period] for part in data)
    return dict(**metrics(values), months=len(curves), continuous_dd=continuous_dd(curves),
                wiped_months=int((wipes>0).sum()), wiped_accounts=int(wipes.sum()))


def distribution(reports):
    keys = ('mean','median','geometric_pct','continuous_dd','worst','losses','wiped_months')
    quantiles = {}
    for key in keys:
        v = np.array([s[key] for s in reports])
        quantiles[key] = dict(min=float(v.min()),median=float(np.median(v)),max=float(v.max()))
    return dict(positive_starts=sum(s['geometric_pct']>0 for s in reports),**quantiles)


def market_data(folder, december):
    daily, prices, rates = inputs(folder, december)
    if tuple(prices.columns) != SYMBOLS:
        raise ValueError('BTC/ETH order')
    return daily, prices, rates, *extremes(folder, prices)


def simulate_market(folder, december):
    daily, prices, rates, high, low = market_data(folder, december)
    return prices, rates, high, low, signals(daily, prices.index)


def boundaries(offset):
    if offset not in range(28):
        raise ValueError('Start offset outside 0..27')
    end = '2026-11-01' if offset else '2026-12-01'
    return pd.date_range('2021-01-01',end,freq='MS',tz='UTC') + pd.Timedelta(days=offset)


def evaluate(market, scenario, offset):
    cost, delay = SCENARIOS[scenario]
    trace = []
    b = boundaries(offset)
    rows = replay(*market,list(RULES.values()),b,stress=cost,delay=delay,trace=trace)
    trace = np.asarray(trace)
    for name,components in PORTFOLIOS.items():
        cash = allocations(rows[:,0,0],components)
        yield name, cash, rows, portfolio(trace,rows,cash)


def study(folder, december, out):
    market = simulate_market(folder,december)
    report = dict(usd_per_month=1000, side_cost=SIDE_COST, reserve_proxy=.01,
        note='Retrospective selection. 35 calendar months and 34 equal-count windows per start day. Starts overlap.',
        rules={k:encode(v) for k,v in RULES.items()},
        components={k:[dict(rule=t,share=w,policy=asdict(p)) for t,w,p in parts]
                    for k,parts in PORTFOLIOS.items()}, methods={})
    table = {'month':boundaries(0)[:-1].strftime('%Y-%m')}
    offsets = []
    for scenario in SCENARIOS:
        # Full sensitivity to the start date in both the normal and combined stresses.
        # The intermediate double-cost run isolates execution costs on calendar months.
        for offset in range(1 if scenario=='double' else 28):
            for name, cash, rows, data in evaluate(market,scenario,offset):
                info = report['methods'].setdefault(name,{})
                if not offset:
                    info[scenario] = summary(data,slice(START,None))
                    table[name+'_'+scenario] = data[0][:,0]
                    if scenario=='standard':
                        info['annual'] = {str(year):summary(data,boundaries(0)[:-1].year==year)
                                          for year in range(2021,2027)}
                        info['all'] = summary(data,slice(None))
                        table[name+'_dd'] = data[0][:,1]
                        table[name+'_cost'] = data[0][:,2]
                        table[name+'_wiped_accounts'] = data[2]
                        for i,tag in enumerate(RULES):
                            if cash[:,i].any():
                                table[name+'_'+tag+'_weight'] = cash[:,i]
                                table[name+'_'+tag+'_net'] = cash[:,i]*rows[:,i,0]
                if scenario!='double':
                    # 2024-01 through 2026-10 starts for every day, including the first.
                    aligned = summary(data,slice(START,START+34))
                    offsets.append(dict(method=name,scenario=scenario,day=offset+1,**aligned))
        if scenario!='double':
            for name,info in report['methods'].items():
                sample = [x for x in offsets if x['method']==name and x['scenario']==scenario]
                info[scenario+'_calendar'] = distribution(sample)
                print(scenario,name,*[round(info[scenario][k],2) for k in (
                    'mean','median','continuous_dd','worst','losses')],info[scenario+'_calendar']['positive_starts'],
                    *(round(info[scenario+'_calendar'][k]['median'],2) for k in (
                        'mean','geometric_pct','continuous_dd')),flush=True)
    out.write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
    pd.DataFrame(table).to_csv(out.with_suffix('.csv'),index=False,float_format='%.8f')
    pd.DataFrame(offsets).to_csv(out.with_name(out.stem+'-starts.csv'),index=False,float_format='%.8f')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('folder','december','output'):
        parser.add_argument(key,type=Path)
    args = parser.parse_args()
    study(args.folder,args.december,args.output)

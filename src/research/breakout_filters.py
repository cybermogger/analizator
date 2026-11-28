"""Causal breakout filters selected on known periods before an autumn 2025 check."""
import argparse
import hashlib
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .signal_audit import write_json
from .swing_search import capital, exit_trade, features, read
from .strategy_challenge import ms

CFG=dict(rule="breakout",hours=72,stop=.03,target=.03,trailing=False)


def entry_features(data):
    close=pd.Series(data["close"])
    change=close.diff().abs()
    efficiency=close.diff(288).abs()/change.rolling(288).sum().replace(0,np.nan)
    volume=pd.Series(data["volume"])
    relative_volume=volume.rolling(12).mean()/volume.rolling(288).mean()
    high=pd.Series(data["high"]).rolling(288).max().shift(1)
    low=pd.Series(data["low"]).rolling(288).min().shift(1)
    side=np.where(close>high,1,np.where(close<low,-1,0))
    confirmed=np.where(side==1,close.shift(1)>high.shift(1),close.shift(1)<low.shift(1))
    return dict(strength=features(data,"trend"),efficiency=efficiency.to_numpy(),
                volume=relative_volume.to_numpy(),side=side,confirmed=np.asarray(confirmed))


def generate(history,flt):
    indicators={symbol:entry_features(data) for symbol,data in history.items()}
    btc=indicators["BTCUSDT"]
    result=[]
    for symbol,data in history.items():
        f=indicators[symbol]
        if not np.array_equal(data["open_time"],history["BTCUSDT"]["open_time"]):
            raise ValueError("BTC timestamps differ")
        allowed=0
        for i in range(576,len(f["side"])-865,12):
            side=int(f["side"][i])
            if (i<allowed or not side or not all(np.isfinite(f[k][i]) for k in ("strength","efficiency","volume"))
                    or side*f["strength"][i]<1):
                continue
            if f["efficiency"][i]<flt["efficiency"] or f["volume"][i]<flt["volume"]:
                continue
            if flt["btc"] and side*btc["strength"][i]<=0:
                continue
            if flt["confirmed"] and not f["confirmed"][i]:
                continue
            j,price,reason=exit_trade(data,i+1,side,.03,.03,864,False)
            entry=float(data["open"][i+1])
            start=int(data["open_time"][i+1])
            funding=float(side*data["funding_rate"][
                (data["funding_time"]>=start)&(data["funding_time"]<=data["open_time"][j])].sum())
            ratio=price/entry
            fees=.0005*(1+ratio)
            result.append(dict(symbol=symbol,entry_at_ms=start,exit_at_ms=int(data["close_time"][j]),
                entry=entry,exit=price,exit_reason=reason,direction="LONG" if side==1 else "SHORT",
                stop_loss=entry*(1-side*.03),take_profit=entry*(1+side*.03),
                fees=fees,spread=.0002,slippage=.0004,funding=funding,gross_return=side*(ratio-1),
                net_return=side*(ratio-1)-fees-.0006-funding,planned_risk=.159,
                efficiency=float(f["efficiency"][i]),relative_volume=float(f["volume"][i]),
                btc_strength=float(btc["strength"][i]),
                liquidity_cap=float(data["volume"][i]*data["close"][i]*.01)))
            allowed=j+1
    return result


def source_hash():
    digest=hashlib.sha256()
    for name in ("breakout_filters.py","swing_search.py"):
        digest.update(Path(__file__).with_name(name).read_text(encoding="utf-8").encode())
    return digest.hexdigest()


def select(development,december,january,report):
    samples=[read(p) for p in (development,december,january)]
    results=[]
    for efficiency,volume,btc,confirmed in itertools.product((0.,.1,.2),(0.,1.25),(False,True),(False,True)):
        flt=dict(efficiency=efficiency,volume=volume,btc=btc,confirmed=confirmed)
        main=generate(samples[0],flt)
        periods=[capital([r for r in main if ms(a)<=r["entry_at_ms"] and r["exit_at_ms"]<ms(b)])[0]
                 for a,b in (("2026-05-01","2026-07-01"),("2026-07-01","2026-09-01"),
                             ("2026-09-01","2026-11-01"))]
        periods.extend(capital(generate(sample,flt))[0] for sample in samples[1:])
        results.append(dict(filters=flt,periods=periods))
        print(len(results),flush=True)
    def rank(c):
        return (min(s["trades"] for s in c["periods"])>=10,
                min(s["profit"] for s in c["periods"]),sum(s["profit"] for s in c["periods"]))
    write_json(report,dict(selected=max(results,key=rank),candidates=results,source_sha256=source_hash(),
        selection="Prefer >=10 trades per known partition, maximize worst profit then sum.",
        periods=["May-June 2026","July-August 2026","September-October 2026","December 2025","January 2026"],
        reserved="October-November 2025, one selected candidate, no retuning."))


def check(folder,report):
    selection=json.loads(report.read_text())
    if selection["source_sha256"]!=source_hash():
        raise ValueError("Source changed after selection")
    rows=generate(read(folder),selection["selected"]["filters"])
    stats,fills=capital(rows)
    periods=[]
    for a,b in (("2025-10-01","2025-11-01"),("2025-11-01","2025-12-01")):
        subset=[r for r in rows if ms(a)<=r["entry_at_ms"] and r["exit_at_ms"]<ms(b)]
        periods.append(dict(start=a,stats=capital(subset)[0],double_costs=capital(subset,2)[0]))
    result=dict(selected=selection["selected"],stats=stats,double_costs=capital(rows,2)[0],periods=periods,
        selection_sha256=hashlib.sha256(report.read_bytes()).hexdigest(),
        goal_reached=bool(all(p["stats"]["profit"]>=100 for p in periods)),
        note="Retrospective independent regime check; periods precede development.")
    write_json(report.with_suffix(".test.json"),result)
    pd.DataFrame(fills).to_csv(report.with_suffix(".fills.csv"),index=False)
    print(json.dumps(result),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("select","check"))
    parser.add_argument("--data",type=Path,required=True)
    parser.add_argument("--december",type=Path)
    parser.add_argument("--january",type=Path)
    parser.add_argument("--report",type=Path,required=True)
    args=parser.parse_args()
    if args.action=="select":
        select(args.data,args.december,args.january,args.report)
    else:
        check(args.data,args.report)

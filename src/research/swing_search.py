"""Longer holding periods with causal trailing stops and a reserved January check."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .signal_audit import SYMBOLS, write_json
from .signal_policy import first_exit
from .strategy_challenge import load_market, ms


def read(folder):
    return {symbol:load_market(folder,symbol) for symbol in SYMBOLS}


def features(data,rule):
    close=pd.Series(data["close"])
    fast=close.ewm(span=48,adjust=False).mean()
    slow=close.ewm(span=576,adjust=False).mean()
    volatility=close.pct_change().rolling(288).std()
    strength=(fast/slow-1)/(volatility*np.sqrt(48))
    if rule=="breakout":
        high=pd.Series(data["high"]).rolling(288).max().shift(1)
        low=pd.Series(data["low"]).rolling(288).min().shift(1)
        strength=strength.where((close>high)|(close<low),0.)
    if rule=="fade":
        strength=-(close/slow-1)/(volatility*np.sqrt(288))
    return strength.to_numpy()


def exit_trade(data,index,side,stop,target,steps,trailing):
    if not trailing:
        return first_exit(data,index,side,stop,target,steps)
    entry=data["open"][index]
    sl=entry*(1-side*stop)
    tp=entry*(1+side*target)
    for j in range(index,index+steps):
        op,hi,lo=(data[k][j] for k in ("open","high","low"))
        if side*(op-sl)<=0:
            return j,float(op),"SL_GAP"
        hit_sl=lo<=sl if side==1 else hi>=sl
        hit_tp=hi>=tp if side==1 else lo<=tp
        if hit_sl:
            return j,float(sl),"SL_AMBIGUOUS" if hit_tp else "SL"
        if hit_tp:
            return j,float(tp),"TP"
        # Current bar extremes only change the stop used by the next bar.
        sl=max(sl,hi*(1-stop)) if side==1 else min(sl,lo*(1+stop))
    j=index+steps-1
    return j,float(data["close"][j]),"TIME"


def trades(history,cfg):
    result=[]
    steps=cfg["hours"]*12
    for symbol,data in history.items():
        strengths=features(data,cfg["rule"])
        allowed=0
        for i in range(576,len(strengths)-steps-1,12):
            if i<allowed or not np.isfinite(strengths[i]) or abs(strengths[i])<1:
                continue
            side=1 if strengths[i]>0 else -1
            j,price,reason=exit_trade(data,i+1,side,cfg["stop"],cfg["target"],steps,cfg["trailing"])
            entry=float(data["open"][i+1])
            start=int(data["open_time"][i+1])
            funding=float(side*data["funding_rate"][
                (data["funding_time"]>=start)&(data["funding_time"]<=data["open_time"][j])].sum())
            ratio=price/entry
            fees=.0005*(1+ratio)
            result.append(dict(symbol=symbol,entry_at_ms=start,exit_at_ms=int(data["close_time"][j]),
                entry=entry,exit=price,exit_reason=reason,direction="LONG" if side==1 else "SHORT",
                stop_loss=entry*(1-side*cfg["stop"]),take_profit=entry*(1+side*cfg["target"]),
                fees=fees,spread=.0002,slippage=.0004,funding=funding,
                gross_return=side*(ratio-1),net_return=side*(ratio-1)-fees-.0006-funding,
                planned_risk=(cfg["stop"]+.0018)*5,
                liquidity_cap=float(data["volume"][i]*data["close"][i]*.01)))
            allowed=j+1
    return result


def capital(rows,stress=1.):
    equity=peak=10000.
    drawdown=0.
    active=[]
    fills=[]
    skipped=0
    def settle(now):
        nonlocal equity,peak,drawdown,active
        due=sorted([r for r in active if r["exit_at_ms"]<=now],key=lambda r:(r["exit_at_ms"],r["symbol"]))
        active=[r for r in active if r["exit_at_ms"]>now]
        for row in due:
            equity+=row["pnl"]
            peak=max(peak,equity)
            drawdown=max(drawdown,1-equity/peak)
    for row in sorted(rows,key=lambda r:(r["entry_at_ms"],r["symbol"])):
        settle(row["entry_at_ms"])
        if equity<=0 or len(active)>=4:
            skipped+=1
            continue
        margin=min(equity*.10,equity*.005/row["planned_risk"],row["liquidity_cap"]/5)
        if sum(r["margin"] for r in active)+margin>equity*.40+1e-8:
            skipped+=1
            continue
        net=row["net_return"]-(stress-1)*(row["fees"]+row["spread"]+row["slippage"])
        filled=dict(row,margin=margin,notional=margin*5,pnl=margin*5*net)
        fills.append(filled)
        active.append(filled)
    settle(float("inf"))
    gain=sum(r["pnl"] for r in fills if r["pnl"]>0)
    loss=-sum(r["pnl"] for r in fills if r["pnl"]<0)
    n=len(fills)
    stats=dict(final_equity=equity,profit=equity-10000,return_percent=(equity/10000-1)*100,
        trades=n,winrate=100*sum(r["pnl"]>0 for r in fills)/n if n else None,
        profit_factor=gain/loss if loss else None,closed_drawdown_percent=drawdown*100,
        active_days=len({r["entry_at_ms"]//86400000 for r in fills}),skipped_capacity=skipped,
        leverage=5,risk_percent=.5,maximum_positions=4,margin_cap_percent=40)
    return stats,fills


def code_hash():
    return hashlib.sha256(Path(__file__).read_text(encoding="utf-8").encode()).hexdigest()


def search(folder,rule,report):
    history=read(folder)
    results=[]
    for hours in (24,72):
        for stop in (.015,.03):
            for target in (.03,.06):
                for trailing in (False,True):
                    cfg=dict(rule=rule,hours=hours,stop=stop,target=target,trailing=trailing)
                    rows=trades(history,cfg)
                    blocks=[capital([r for r in rows if ms(a)<=r["entry_at_ms"] and r["exit_at_ms"]<ms(b)])[0]
                       for a,b in (("2026-05-01","2026-07-01"),("2026-07-01","2026-09-01"),
                                   ("2026-09-01","2026-11-01"))]
                    total=capital(rows)[0]
                    results.append(dict(config=cfg,blocks=blocks,total=total))
                    print(rule,len(results),flush=True)
    write_json(report,dict(candidates=results,source_sha256=code_hash(),
             data_sha256={s:hashlib.sha256((folder/(s+".npz")).read_bytes()).hexdigest() for s in SYMBOLS}))


def freeze(inputs,report):
    runs=[json.loads(p.read_text()) for p in inputs]
    if any(r["source_sha256"]!=code_hash() for r in runs):
        raise ValueError("Code changed")
    candidates=[c for r in runs for c in r["candidates"]]
    def rank(c):
        return (min(s["trades"] for s in c["blocks"])>=20,
                min(s["profit"] for s in c["blocks"]),c["total"]["profit"])
    write_json(report,dict(selected=max(candidates,key=rank),candidates=candidates,
        source_sha256=code_hash(),data_sha256=runs[0]["data_sha256"],
        selection="Prefer >=20 fills in every two-month block; maximize worst block profit, then total.",
        reserved_period="January 2026; retrospective independent check; one candidate."))


def test(folder,report):
    lock=json.loads(report.read_text())
    if lock["source_sha256"]!=code_hash():
        raise ValueError("Code changed after selection")
    rows=trades(read(folder),lock["selected"]["config"])
    stats,fills=capital(rows)
    stress=capital(rows,2)[0]
    result=dict(selected=lock["selected"],stats=stats,double_costs=stress,
        goal_reached=bool(stats["profit"]>=100),selection_sha256=hashlib.sha256(report.read_bytes()).hexdigest(),
        data_sha256={s:hashlib.sha256((folder/(s+".npz")).read_bytes()).hexdigest() for s in SYMBOLS},
        period="January 2026, retrospective independent check")
    write_json(report.with_suffix(".test.json"),result)
    pd.DataFrame(fills).to_csv(report.with_suffix(".fills.csv"),index=False)
    print(json.dumps(result),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=("search","freeze","test"))
    p.add_argument("--data",type=Path)
    p.add_argument("--rule",choices=("trend","breakout","fade"))
    p.add_argument("--inputs",type=Path,nargs="+")
    p.add_argument("--report",type=Path,required=True)
    a=p.parse_args()
    if a.action=="search":
        search(a.data,a.rule,a.report)
    elif a.action=="freeze":
        freeze(a.inputs,a.report)
    else:
        test(a.data,a.report)

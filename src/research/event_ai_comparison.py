"""Replay frozen event cases against public candles. No network or credential access."""
import argparse
import hashlib
import json
from pathlib import Path
import re

import numpy as np

from .signal_audit import trade_record, write_json
from .signal_policy import ProfitPolicy
from src.events.ai_review import validate_review


def portfolio(rows,charges=()):
    equity=peak=10000.
    drawdown=0.
    active=[]
    fills=[]
    skipped=0
    fee_events=iter(sorted(charges,key=lambda c:c["at_ms"]))
    charge=next(fee_events,None)
    def settle(now):
        nonlocal equity,peak,drawdown,active,charge
        while True:
            due=min(active,key=lambda r:(r["exit_at_ms"],r["case_id"])) if active else None
            close_at=due["exit_at_ms"] if due else float("inf")
            fee_at=charge["at_ms"] if charge else float("inf")
            if min(close_at,fee_at)>now or close_at==fee_at==float("inf"):
                break
            if fee_at<=close_at:
                equity-=charge["usd"]
                charge=next(fee_events,None)
            else:
                equity+=due["pnl"]
                active.remove(due)
            peak=max(peak,equity)
            drawdown=max(drawdown,1-equity/peak)
    for row in sorted(rows,key=lambda r:(r["entry_at_ms"],r["case_id"])):
        settle(row["entry_at_ms"])
        if equity<=0 or len(active)>=4 or any(p["symbol"]==row["symbol"] for p in active):
            skipped+=1
            continue
        margin=min(equity*.1,equity*.0025/max(row["planned_margin_risk"],.001),
                   row["liquidity_notional_cap"]/5)
        if sum(p["margin"] for p in active)+margin>equity*.4+1e-8:
            skipped+=1
            continue
        pos=dict(row,margin=margin,notional=margin*5,pnl=margin*5*row["net_return"])
        active.append(pos)
        fills.append(pos)
    settle(float("inf"))
    gain=sum(p["pnl"] for p in fills if p["pnl"]>0)
    loss=-sum(p["pnl"] for p in fills if p["pnl"]<0)
    return dict(final_equity=equity,net_profit=equity-10000,trades=len(fills),
        profit_factor=gain/loss if loss else None,
        net_winrate_percent=100*sum(p["pnl"]>0 for p in fills)/len(fills) if fills else None,
        closed_drawdown_percent=drawdown*100,skipped_capacity=skipped,
        risk_percent=.25,leverage=5,maximum_positions=4)


def compare(cases,reviews,charges,data_dir,instrument_map):
    review_map={r["case_id"]:r for r in reviews}
    if len(review_map)!=len(reviews) or len({c["case_id"] for c in cases})!=len(cases):
        raise ValueError("Duplicate case/review identity")
    arms={key:[] for key in ("baseline","events","ai_with_fallback","paired_baseline","paired_ai")}
    skipped=late=real=fake=0
    dataset_hashes={}
    charge_ids={c["request_id"] for c in charges}
    missing_charge=False
    for case in cases:
        iid=case["instrument_id"]
        symbol=instrument_map.get(iid)
        if not symbol or not re.fullmatch("[A-Z0-9_]{3,40}",symbol):
            skipped+=1
            continue
        file=data_dir/(symbol+".npz")
        with np.load(file,allow_pickle=False) as archive:
            arrays={k:archive[k] for k in archive.files}
        dataset_hashes[symbol]=hashlib.sha256(file.read_bytes()).hexdigest()
        decision=int(case["decision_at_ms"])
        # All arms enter the same first complete bar after the frozen decision.
        entry=int(np.searchsorted(arrays["open_time"],decision,side="right"))
        steps={"1h":12,"2h":24}[case["horizon"]]
        if (entry==0 or entry+steps>len(arrays["open"]) or arrays["open_time"][entry]-decision>300_000
                or np.any(np.diff(arrays["open_time"][entry-1:entry+steps])!=300_000)):
            skipped+=1
            continue
        plan=case["plan"]
        sign=1 if case["direction"]=="LONG" else -1
        stop=abs(float(plan["stop_loss"])/float(plan["entry"])-1)
        target=abs(float(plan["take_profit"])/float(plan["entry"])-1)
        if not all(np.isfinite(v) and 0<v<=.2 for v in (stop,target)):
            skipped+=1
            continue
        row=trade_record(symbol,"event-ab",arrays,entry-1,sign,stop,target,steps,ProfitPolicy())
        row["case_id"]=case["case_id"]
        arms["baseline"].append(row)
        if case["event_context"]["event_filter_pass"]:
            arms["events"].append(row)
        review=review_map.get(case["case_id"])
        timely=False
        if review:
            if review.get("provenance")=="openai":
                packet_hash=hashlib.sha256(json.dumps(case,ensure_ascii=False,sort_keys=True,allow_nan=False).encode()).hexdigest()
                if review.get("packet_sha256")!=packet_hash:
                    raise ValueError("AI review belongs to a different frozen packet")
                if review.get("request_id") not in charge_ids:
                    missing_charge=True
                validate_review({k:review[k] for k in ("verdict","reason","evidence_ids")},case)
                timely=decision<=review["completed_at_ms"]<row["entry_at_ms"]
                if timely:
                    real+=1
                else:
                    late+=1
            else:
                fake+=1
        if timely:
            arms["paired_baseline"].append(row)
            if review["verdict"]!="block":
                arms["paired_ai"].append(row)
        if not timely or review["verdict"]!="block":
            arms["ai_with_fallback"].append(row)
    cost_unknown=missing_charge or any(c.get("cost_usd") is None for c in charges)
    fees=[dict(at_ms=c["at_ms"],usd=float(c["cost_usd"] if c.get("cost_usd") is not None
             else c["reserved_usd"])) for c in charges]
    if any(not np.isfinite(c["usd"]) or c["usd"]<0 for c in fees):
        raise ValueError("Invalid API costs")
    stats={name:portfolio(rows,fees if name in ("ai_with_fallback","paired_ai") else ())
           for name,rows in arms.items()}
    status="MEASURED_RESEARCH" if real and not cost_unknown else "NOT_EVALUABLE"
    return dict(status=status,arms=stats,real_timely_reviews=real,late_reviews=late,
        ignored_fixture_reviews=fake,skipped_missing_history_or_mapping=skipped,
        api_cost_usd=sum(c["usd"] for c in fees),api_cost_complete=not cost_unknown,
        delta_ai_vs_baseline=stats["ai_with_fallback"]["net_profit"]-stats["baseline"]["net_profit"]
            if real and not cost_unknown else None,
        dataset_sha256=dataset_hashes,
        assumptions=["Conditional research plans, including unpromoted candidates.",
                     "Same next-full-5m-open entry and stop-first OHLC replay for every arm.",
                     "Standard fees 5bps per side, spread 2bps, slippage 4bps and historical funding.",
                     "Missing, failed, late or abstaining AI reviews fall back to baseline.",
                     "API expenses including failed requests affect cash before later position sizing.",
                     "Unknown API charges use reserved upper estimates and invalidate measured delta.",
                     "4 positions, one per symbol, 0.25% equity risk, 5x leverage, max 40% margin.",
                     "Uncertainty, regime stability and LLM memorization require separate forward evaluation."])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--evidence",type=Path,required=True)
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--instrument-map",type=Path,required=True)
    p.add_argument("--report",type=Path,required=True)
    a=p.parse_args()
    content=json.loads(a.evidence.read_text(encoding="utf-8"))
    if not content.get("complete",False) or content.get("protocol")!="event-ab-v1":
        raise ValueError("A complete event-ab-v1 export is required")
    mapping=json.loads(a.instrument_map.read_text(encoding="utf-8"))
    result=compare(content["cases"],content["reviews"],content["charges"],a.data,mapping)
    result["evidence_sha256"]=hashlib.sha256(a.evidence.read_bytes()).hexdigest()
    result["source_sha256"]=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    write_json(a.report,result)
    print(json.dumps(dict(status=result["status"],delta=result["delta_ai_vs_baseline"])))

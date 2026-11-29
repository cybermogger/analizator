"""Immutable research cases. Reviews never mutate production trade eligibility."""
import asyncio
import hashlib
import json
import time

from src.events.ai_review import OpenAIReviewer, ReviewUnavailable
from src.events.trade_context import context


class EventAIService:
    def __init__(self,storage,events,settings=None):
        self.storage,self.events,self.cfg=storage,events,settings or {}
        self.reviewer=OpenAIReviewer(storage,self.cfg)
        self.last_error=None
        storage.execute("""CREATE TABLE IF NOT EXISTS event_ai_cases_v1(
            case_id TEXT PRIMARY KEY,decision_ms INTEGER NOT NULL,payload_json TEXT NOT NULL)""")
        storage.execute("CREATE INDEX IF NOT EXISTS event_ai_decision_v1 ON event_ai_cases_v1(decision_ms)")
        storage.execute("""CREATE TABLE IF NOT EXISTS event_ai_results_v1(
            case_id TEXT PRIMARY KEY,completed_ms INTEGER NOT NULL,payload_json TEXT NOT NULL)""")
        for table in ("event_ai_cases_v1","event_ai_results_v1"):
            for operation in ("UPDATE","DELETE"):
                storage.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()}
                    BEFORE {operation} ON {table}
                    BEGIN SELECT RAISE(ABORT,'immutable research evidence'); END""")

    def capture(self,card,forecast,now):
        plan=forecast.get("trade_plan") or {}
        if forecast.get("horizon") not in ("1h","2h") or not plan or plan.get("direction") not in ("LONG","SHORT"):
            return
        if card.get("venue")!="binance-usdm" or card.get("quote")!="USDT":
            return
        asset=card.get("canonical_asset_id")
        if not asset:
            return
        key=hashlib.sha256(json.dumps([forecast["instrument_id"],forecast["horizon"],
                    now//900_000,forecast["model_version"],"event-context-v1"]).encode()).hexdigest()
        if self.storage.query("SELECT 1 FROM event_ai_cases_v1 WHERE case_id=?",(key,)):
            return
        count=self.storage.query("SELECT COUNT(*) n FROM event_ai_cases_v1 WHERE decision_ms>=?",
                                 (now-now%86_400_000,))[0]["n"]
        if count>=int(self.cfg.get("maximum_cases_per_day",500)):
            return
        events=self.events.repository.latest_events(100,as_of_ms=now)
        packet=dict(case_id=key,decision_at_ms=now,instrument_id=forecast["instrument_id"],
            canonical_asset_id=asset,horizon=forecast["horizon"],direction=plan["direction"],
            plan=plan,baseline_eligible=forecast.get("eligible",False),
            baseline_model=forecast["model_version"],
            probabilities=forecast.get("probabilities"),
            event_context=context(events,asset,plan["direction"],now),
            entry_protocol="First full 5m bar strictly after decision; same delayed entry in all arms.",
            scope="Conditional research candidates, separate from promoted trading signals.")
        self.storage.execute("INSERT OR IGNORE INTO event_ai_cases_v1 VALUES(?,?,?)",
                             (key,now,json.dumps(packet,ensure_ascii=False,allow_nan=False)))

    async def run_forever(self):
        while True:
            if self.cfg.get("allow_paid_requests",False):
                rows=self.storage.query("""SELECT c.* FROM event_ai_cases_v1 c
                    LEFT JOIN event_ai_results_v1 r USING(case_id)
                    WHERE r.case_id IS NULL AND c.decision_ms>=? ORDER BY c.decision_ms LIMIT 2""",
                    (int(time.time()*1000)-60_000,))
                for row in rows:
                    try:
                        result=await self.reviewer.review(json.loads(row["payload_json"]))
                        self.storage.execute("INSERT OR IGNORE INTO event_ai_results_v1 VALUES(?,?,?)",
                            (row["case_id"],result["completed_at_ms"],json.dumps(result,ensure_ascii=False)))
                        self.last_error=None
                    except ReviewUnavailable as exc:
                        self.last_error=str(exc)
                    except Exception:
                        self.last_error="REVIEW_FAILED"
            await asyncio.sleep(10)

    def status(self):
        cases=self.storage.query("SELECT COUNT(*) n FROM event_ai_cases_v1")[0]["n"]
        reviews=self.storage.query("SELECT COUNT(*) n FROM event_ai_results_v1")[0]["n"]
        billing=self.storage.query("""SELECT COUNT(*) n,COALESCE(SUM(cost_usd),0) cost,
            SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END) unknown
            FROM event_ai_requests_v1""")[0]
        return dict(mode="API_ENABLED" if self.cfg.get("allow_paid_requests",False) else "OFFLINE",
            cases=cases,reviews=reviews,api_calls=billing["n"],api_cost_usd=billing["cost"],
            unknown_cost_requests=int(billing["unknown"] or 0),last_error=self.last_error,
            comparison_status="AWAITING_REVIEW_AND_PRICE_REPLAY",
            note="Снимки фиксируются до исхода сделки. Для сравнения нужны ответы модели и закрытые свечи с funding.")

    def export(self):
        cases=[json.loads(r["payload_json"]) for r in self.storage.query(
            "SELECT payload_json FROM event_ai_cases_v1 ORDER BY decision_ms LIMIT 10000")]
        reviews=[dict(case_id=r["case_id"],**json.loads(r["payload_json"])) for r in self.storage.query(
            "SELECT case_id,payload_json FROM event_ai_results_v1 ORDER BY completed_ms LIMIT 10000")]
        charges=self.storage.query("""SELECT request_id,at_ms,reserved_usd,cost_usd,status
            FROM event_ai_requests_v1 ORDER BY at_ms LIMIT 10000""")
        complete=all(self.storage.query(f"SELECT COUNT(*) n FROM {table}")[0]["n"]<=10000
                     for table in ("event_ai_cases_v1","event_ai_results_v1","event_ai_requests_v1"))
        return dict(cases=cases,reviews=reviews,charges=charges,protocol="event-ab-v1",complete=complete)

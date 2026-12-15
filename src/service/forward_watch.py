"""Forward observations from real-time BBO. Independent of demo balances and user actions."""
import json
import math

from src.dashboard.relative import HOUR, QUARTER, confirmed, relative_watch
from src.providers.common import now_ms
from src.research.market72 import COST, NOTIONAL

HORIZONS = {'relative': 24, 'market72': 72}


class ForwardWatch:
    """One immutable observation per setup. Never backfill an entry with historical prices."""

    def __init__(self, storage, market):
        self.storage = storage
        self.market = market
        storage.execute("""CREATE TABLE IF NOT EXISTS signal_forward_v1 (
            method TEXT NOT NULL, instrument_id TEXT NOT NULL, base TEXT NOT NULL,
            decision_ms INTEGER NOT NULL, seen_ms INTEGER NOT NULL,
            side TEXT NOT NULL, notional REAL NOT NULL, status TEXT NOT NULL,
            entry_ms INTEGER, entry_price REAL, entry_received_ms INTEGER, entry_exchange_ms INTEGER,
            due_ms INTEGER, exit_ms INTEGER, exit_price REAL,
            exit_received_ms INTEGER, exit_exchange_ms INTEGER, net REAL,
            PRIMARY KEY(method,instrument_id,decision_ms)
        )""")
        storage.execute("""CREATE INDEX IF NOT EXISTS signal_forward_pending_v1
            ON signal_forward_v1(status,due_ms)""")
        storage.execute("""CREATE TABLE IF NOT EXISTS signal_coverage_v1 (
            method TEXT NOT NULL, decision_ms INTEGER NOT NULL, first_seen_ms INTEGER NOT NULL,
            PRIMARY KEY(method,decision_ms)
        )""")
        # A separate row only appears after a complete, bracketed funding history
        # becomes available. Provisional observations retain their original P&L.
        storage.execute("""CREATE TABLE IF NOT EXISTS signal_funding_v1 (
            method TEXT NOT NULL, instrument_id TEXT NOT NULL, decision_ms INTEGER NOT NULL,
            received_at_ms INTEGER NOT NULL, events TEXT NOT NULL, funding REAL NOT NULL,
            PRIMARY KEY(method,instrument_id,decision_ms)
        )""")
        self._covered = {}
        self._retried = {}

    async def sample(self):
        now = now_ms()
        quotes = self.market.paper_markets.quotes(now)
        feed = self.market.relative_feed
        for method in HORIZONS:
            watch = relative_watch(feed, quotes, now, market72=method == 'market72')
            self.observe(method, watch, quotes, now)
        self.settle(quotes, now)

    def observe(self, method, watch, quotes, now):
        decision = watch['decision_ms']
        if watch['status'] != 'observed' or not decision <= now < decision + HOUR:
            return
        if (len(watch['rows']) == 11 and decision + QUARTER <= now < decision + 2*QUARTER
                and self._covered.get(method) != decision):
            self.storage.execute("INSERT OR IGNORE INTO signal_coverage_v1 VALUES (?,?,?)",
                                 (method, decision, now))
            self._covered[method] = decision
        for row in watch['rows']:
            if row['state'] not in {'pending', 'no_quote', 'spread', 'ready', 'expired'}:
                continue
            iid = row['instrument_id']
            key = (method, iid, decision)
            self.storage.execute("""INSERT OR IGNORE INTO signal_forward_v1
                (method,instrument_id,decision_ms,base,seen_ms,side,notional,status)
                VALUES (?,?,?,?,?,?,?,'waiting')""",
                (*key, row['base'], now, row['side'], row.get('notional', NOTIONAL)))
            q = quotes.get(iid)
            if (row['state'] != 'ready' or now >= decision + 2*QUARTER
                    or not confirmed(q, iid, row['base'], decision + QUARTER, now)):
                continue
            price = q['ask' if row['side'] == 'long' else 'bid']
            self.storage.execute("""UPDATE signal_forward_v1 SET status='open',entry_ms=?,
                entry_price=?,entry_received_ms=?,entry_exchange_ms=?,due_ms=?
                WHERE method=? AND instrument_id=? AND decision_ms=? AND status='waiting' AND side=?""",
                (now, price, q['received_at_ms'], q.get('exchange_time_ms'),
                 now + HORIZONS[method]*HOUR, *key, row['side']))

    def settle(self, quotes, now):
        expired = now - 2*QUARTER
        if self.storage.query("""SELECT 1 FROM signal_forward_v1
                WHERE status='waiting' AND decision_ms<=? LIMIT 1""", (expired,)):
            self.storage.execute("""UPDATE signal_forward_v1 SET status='missed'
                WHERE status='waiting' AND decision_ms<=?""", (expired,))
        for pos in self.storage.query("""SELECT * FROM signal_forward_v1
                WHERE status='open' AND due_ms<=?""", (now,)):
            iid = pos['instrument_id']
            q = quotes.get(iid)
            if not confirmed(q, iid, pos['base'], pos['due_ms'], now):
                continue
            sign = 1 if pos['side'] == 'long' else -1
            exit_price = q['bid' if sign == 1 else 'ask']
            entry = pos['entry_price']
            net = pos['notional']/entry * (sign*(exit_price-entry) - COST*(entry+exit_price))
            self.storage.execute("""UPDATE signal_forward_v1 SET status='closed',exit_ms=?,
                exit_price=?,exit_received_ms=?,exit_exchange_ms=?,net=?
                WHERE method=? AND instrument_id=? AND decision_ms=? AND status='open'""",
                (now, exit_price, q['received_at_ms'], q.get('exchange_time_ms'), net,
                 pos['method'], iid, pos['decision_ms']))

    async def reconcile(self):
        """One low-frequency history request per tick, independent of price sampling."""
        from .forward_funding import fetch_funding
        now = now_ms()
        positions = self.storage.query("""SELECT f.* FROM signal_forward_v1 f
            LEFT JOIN signal_funding_v1 USING(method,instrument_id,decision_ms)
            WHERE f.status='closed' AND funding IS NULL AND f.exit_ms BETWEEN ? AND ?
            AND f.exit_ms-f.entry_ms<=? ORDER BY f.exit_ms""", (now-7*24*HOUR, now, 30*24*HOUR))
        self._retried = {k: t for k, t in self._retried.items() if t > now}
        for p in positions:
            key = p['method'], p['instrument_id'], p['decision_ms']
            if now < self._retried.get(key, 0):
                continue
            self._retried[key] = now + HOUR
            events = await fetch_funding(p['base'], p['entry_ms'], p['exit_ms'], now)
            received = now_ms()
            sign = 1 if p['side'] == 'long' else -1
            funding = -sign*p['notional']/p['entry_price']*sum(r*m for _, r, m in events)
            if not events or not math.isfinite(funding) or received < now:
                raise ValueError('Unconfirmed funding history')
            self.storage.execute("""INSERT OR IGNORE INTO signal_funding_v1
                VALUES (?,?,?,?,?,?)""", (*key, received, json.dumps(events, allow_nan=False), funding))
            self._retried.pop(key, None)
            break

    def summary(self):
        result = {}
        for method in HORIZONS:
            stats, = self.storage.query("""SELECT COUNT(*) AS signals,
                COUNT(net) AS closed, COALESCE(SUM(net),0) AS net,
                COUNT(funding) AS settled, SUM(net+funding) AS net_funded,
                COUNT(CASE WHEN net+funding>0 THEN 1 END) AS wins_funded,
                COUNT(CASE WHEN net>0 THEN 1 END) AS wins,
                COUNT(CASE WHEN status='open' THEN 1 END) AS active,
                COUNT(CASE WHEN status='missed' THEN 1 END) AS missed,
                COUNT(CASE WHEN exit_ms>due_ms+60000 THEN 1 END) AS late
                FROM signal_forward_v1 LEFT JOIN signal_funding_v1
                USING(method,instrument_id,decision_ms) WHERE method=?""", (method,))
            coverage, = self.storage.query("""SELECT COUNT(*) AS hours, MIN(decision_ms) AS since_ms,
                MAX(decision_ms) AS last_ms FROM signal_coverage_v1 WHERE method=?""", (method,))
            recent = self.storage.query("""SELECT base,side,decision_ms,status,net,due_ms,notional,funding
                FROM signal_forward_v1 LEFT JOIN signal_funding_v1 USING(method,instrument_id,decision_ms)
                WHERE method=? ORDER BY decision_ms DESC, base LIMIT 5""", (method,))
            result[method] = dict(stats, **coverage, recent=recent)
        return result

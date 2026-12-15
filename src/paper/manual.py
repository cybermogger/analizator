"""A separate, local manual simulator. No exchange client or order routing."""
from __future__ import annotations

import json
import math
import uuid

from src.data.storage import SQLiteStorage


CAPITAL = 1_000.0
FEE_RATE = 0.0005
MAX_LEVERAGE = 20
MAX_AGE_MS = 30_000
_MISSING = "Нет свежей котировки. Дождитесь обновления цены."
_IDENTITY = ("instrument_id", "base", "quote", "venue", "market_type")


def _positive(value):
    if type(value) not in (int, float) or not value > 0:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _text(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and bool(value.strip()) and value.isprintable()


def _quote(quotes, iid, now, position=None):
    q = quotes.get(iid)
    if not isinstance(q, dict) or not all(_text(q.get(k)) for k in _IDENTITY):
        return None
    received = q.get("received_at_ms")
    exchange = q.get("exchange_time_ms")
    expires = q.get("expires_at_ms")
    if (q["instrument_id"] != iid or q["quote"] not in ("USD", "USDT", "USDC")
            or q["market_type"] not in ("spot", "perpetual")
            or type(received) is not int or not 0 < received <= now <= received + MAX_AGE_MS
            or exchange is not None and (type(exchange) is not int or not 0 < exchange <= now <= exchange + MAX_AGE_MS)
            or expires is not None and (type(expires) is not int or expires < now)
            or not _positive(q.get("bid")) or not _positive(q.get("ask")) or q["bid"] > q["ask"]):
        return None
    if position and (any(q[k] != position[k] for k in _IDENTITY)
                     or received < position["entry_received_at_ms"] or now < position["opened_at_ms"]):
        return None
    if position and exchange is not None and exchange < (position["entry_exchange_time_ms"] or 0):
        return None
    return q


def _validate(order):
    if not isinstance(order, dict) or not _text(order.get("request_id")):
        raise ValueError("Отсутствует корректный идентификатор заявки.")
    levels = {"take_profit", "stop_loss"}
    if order.get("action") in ("open", "protect"):
        for key in levels:
            if order.get(key) is not None and not _positive(order[key]):
                raise ValueError("Цена тейк-профита и стоп-лосса должна быть положительной.")
    if "leverage" in order and (type(order["leverage"]) is not int or not 1 <= order["leverage"] <= MAX_LEVERAGE):
        raise ValueError(f"Выберите целое плечо от 1 до {MAX_LEVERAGE}.")
    if order.get("action") == "open":
        if (set(order) - levels - {"simulated_margin"} != {"request_id", "action", "instrument_id", "side", "margin", "leverage"}
                or not _text(order["instrument_id"]) or order["side"] not in ("long", "short")):
            raise ValueError("Проверьте инструмент и направление позиции.")
        if type(order.get("simulated_margin", False)) is not bool:
            raise ValueError("Некорректный режим маржи.")
        if not _positive(order["margin"]):
            raise ValueError("Укажите положительную сумму маржи.")
        order = {**order, "margin": float(order["margin"])}
    elif order.get("action") == "protect":
        if set(order) - {"leverage"} != levels | {"request_id", "action", "position_id"} or not _text(order["position_id"]):
            raise ValueError("Проверьте позицию и оба уровня выхода.")
    elif (order.get("action") != "close" or set(order) != {"request_id", "action", "position_id"}
          or not _text(order["position_id"])):
        raise ValueError("Некорректная заявка на закрытие позиции.")
    return json.dumps(order, sort_keys=True, allow_nan=False)


def _check_levels(order, side, current, entry, leverage, *, opening=False):
    sign = 1 if side == "long" else -1
    for field, direction, label in (("take_profit", sign, "Тейк-профит"), ("stop_loss", -sign, "Стоп-лосс")):
        level = order.get(field)
        # New trades must clear the spread. Later edits can lock in a profit.
        if level is not None and (direction * (level - current) <= 0 or opening and direction * (level - entry) <= 0):
            where = "выше" if direction > 0 else "ниже"
            raise ValueError(f"{label} должен быть {where} текущей цены" +
                             (" и цены входа." if opening else "."))
    liquidation = entry * (1 - sign / leverage) / (1 - sign * FEE_RATE)
    if order.get("stop_loss") is not None and (order["stop_loss"] - liquidation) * sign <= 0:
        raise ValueError("Стоп-лосс должен сработать до ликвидации.")


def _exit_reason(position, price):
    sign = 1 if position["side"] == "long" else -1
    tp, sl = position["take_profit"], position["stop_loss"]
    if tp is not None and (price - tp) * sign >= 0:
        return "take_profit"
    if sl is not None and (price - sl) * sign <= 0:
        return "stop_loss"
    return None


def _mark(position, quote):
    # Value at the price available for an immediate exit. Charge exit fees only at settlement.
    long = position["side"] == "long"
    price = quote["bid" if long else "ask"]
    pnl = (price - position["entry_price"]) * position["units"] * (1 if long else -1)
    notional = price * position["units"]
    if not math.isfinite(pnl) or not math.isfinite(notional):
        raise ValueError(_MISSING)
    return price, pnl, notional * FEE_RATE


class ManualPaper:
    """Isolated margin, dollar equivalents at par, no funding. All fills are simulated."""

    def __init__(self, storage: SQLiteStorage):
        self.storage = storage
        storage.execute("""CREATE TABLE IF NOT EXISTS manual_paper_positions_v1 (
            position_id TEXT PRIMARY KEY, instrument_id TEXT NOT NULL, base TEXT NOT NULL,
            quote TEXT NOT NULL, venue TEXT NOT NULL, market_type TEXT NOT NULL,
            side TEXT NOT NULL, margin REAL NOT NULL, leverage INTEGER NOT NULL,
            units REAL NOT NULL, entry_price REAL NOT NULL, entry_fee REAL NOT NULL,
            entry_received_at_ms INTEGER NOT NULL, opened_at_ms INTEGER NOT NULL,
            exit_price REAL, exit_fee REAL, exit_received_at_ms INTEGER, closed_at_ms INTEGER,
            gross REAL, reason TEXT
        )""")
        # An exchange timestamp is optional on feeds with receive-time fallback.
        with storage._lock, storage._connection:
            for name in ("entry_exchange_time_ms", "exit_exchange_time_ms"):
                storage._ensure_column("manual_paper_positions_v1", name, "INTEGER")
            for name in ("take_profit", "stop_loss"):
                storage._ensure_column("manual_paper_positions_v1", name, "REAL")
            storage._ensure_column("manual_paper_positions_v1", "simulated_margin", "INTEGER DEFAULT 0")
            # Old trades have no reliable attribution. Never infer it from the symbol.
            storage._ensure_column("manual_paper_positions_v1", "entry_source", "TEXT")
        storage.execute("""CREATE UNIQUE INDEX IF NOT EXISTS manual_paper_one_open_v1
            ON manual_paper_positions_v1(instrument_id) WHERE closed_at_ms IS NULL""")
        storage.execute("""CREATE TABLE IF NOT EXISTS manual_paper_requests_v1 (
            request_id TEXT PRIMARY KEY, payload TEXT NOT NULL
        )""")

    @staticmethod
    def _account(db):
        sums = db.execute("""SELECT
            COALESCE(SUM(CASE WHEN gross > 0 THEN gross END), 0.) AS profit,
            COALESCE(SUM(CASE WHEN gross < 0 THEN gross END), 0.) AS loss,
            COALESCE(SUM(entry_fee + COALESCE(exit_fee, 0.)), 0.) AS fees,
            COALESCE(SUM(CASE WHEN closed_at_ms IS NULL THEN margin END), 0.) AS margin
            FROM manual_paper_positions_v1""").fetchone()
        net = sums["profit"] + sums["loss"] - sums["fees"]
        balance = CAPITAL + net
        return dict(capital=CAPITAL, balance=balance, margin=sums["margin"],
                    available=max(0., balance - sums["margin"]), fees=sums["fees"],
                    realized_profit=sums["profit"], realized_loss=sums["loss"], realized_net=net)

    @staticmethod
    def _source_stats(db):
        """All closed trades by opening method, independent of the recent history limit."""
        rows = db.execute("""
            WITH closed AS (
                SELECT CASE WHEN entry_source IN ('relative_v1', 'trend', 'manual')
                            THEN entry_source ELSE 'unknown' END AS source,
                       gross - entry_fee - exit_fee AS net,
                       entry_fee + exit_fee AS fees
                FROM manual_paper_positions_v1 WHERE closed_at_ms IS NOT NULL
            )
            SELECT source, COUNT(*) AS count, SUM(net > 0) AS wins, SUM(net < 0) AS losses,
                   SUM(net) AS net, SUM(fees) AS fees, MIN(net) AS worst
            FROM closed GROUP BY source
        """)
        empty = dict(count=0, wins=0, losses=0, net=0., fees=0., max_loss=0.)
        groups = {name: empty.copy() for name in ("relative_v1", "trend", "manual", "unknown")}
        for row in rows:
            stats = dict(row)
            source = stats.pop("source")
            stats["max_loss"] = min(0., stats.pop("worst"))
            groups[source] = stats
        total = {key: sum(item[key] for item in groups.values())
                 for key in ("count", "wins", "losses", "net", "fees")}
        total["max_loss"] = min(item["max_loss"] for item in groups.values())
        for item in (total, *groups.values()):
            item["breakeven"] = item["count"] - item["wins"] - item["losses"]
            item["avg_net"] = item["net"] / item["count"] if item["count"] else 0.
        return {"total": total, "by_source": groups}

    @staticmethod
    def _open(db, order, quotes, now, source):
        iid, side = order["instrument_id"], order["side"]
        q = _quote(quotes, iid, now)
        if q is None:
            raise ValueError(_MISSING)
        margin, leverage = order["margin"], order["leverage"]
        if q["market_type"] == "spot" and not order.get("simulated_margin") and (side != "long" or leverage != 1):
            raise ValueError("На споте доступен только лонг без плеча.")
        if db.execute("""SELECT 1 FROM manual_paper_positions_v1
                         WHERE instrument_id=? AND closed_at_ms IS NULL""", (iid,)).fetchone():
            raise ValueError("По этому инструменту уже есть открытая позиция.")
        if source == "relative_v1" and db.execute(
                """SELECT 1 FROM manual_paper_positions_v1
                   WHERE instrument_id=? AND entry_source=? AND opened_at_ms>=? LIMIT 1""",
                (iid, source, now - now % 3_600_000)).fetchone():
            raise ValueError("По этому часовому сигналу сделка уже была открыта.")
        notional = margin * leverage
        fee = notional * FEE_RATE
        if margin + fee > ManualPaper._account(db)["available"]:
            raise ValueError("Свободных средств недостаточно для маржи и комиссии за вход.")
        price = q["ask" if side == "long" else "bid"]
        units = notional / price
        if not _positive(units) or fee <= 0:
            raise ValueError("Проверьте сумму и цену позиции.")
        exit_price, pnl, exit_fee = _mark(dict(side=side, entry_price=price, units=units), q)
        _check_levels(order, side, exit_price, price, leverage, opening=True)
        if pnl - exit_fee <= -margin:
            raise ValueError("Спред и комиссия исчерпывают маржу. Вход отклонён.")
        db.execute("""INSERT INTO manual_paper_positions_v1 (
            position_id, instrument_id, base, quote, venue, market_type, side,
            margin, leverage, units, entry_price, entry_fee, entry_received_at_ms, opened_at_ms,
            entry_exchange_time_ms, take_profit, stop_loss, simulated_margin, entry_source
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (uuid.uuid4().hex, *(q[k] for k in _IDENTITY), side,
                    margin, leverage, units, price, fee, q["received_at_ms"], now,
                    q.get("exchange_time_ms"), order.get("take_profit"), order.get("stop_loss"),
                    int(order.get("simulated_margin", False)), source))

    @staticmethod
    def _positions(db, quotes, now, close_id=None):
        active = []
        found = False
        positions = db.execute("""SELECT position_id, instrument_id, base, quote, venue, market_type,
                                  side, margin, leverage, units, entry_price, entry_fee,
                                  entry_received_at_ms, entry_exchange_time_ms, opened_at_ms,
                                  take_profit, stop_loss, simulated_margin, entry_source
                                  FROM manual_paper_positions_v1
                                  WHERE closed_at_ms IS NULL ORDER BY opened_at_ms DESC, rowid DESC""").fetchall()
        for row in positions:
            p = dict(row)
            q = _quote(quotes, p["instrument_id"], now, p)
            close = p["position_id"] == close_id
            found |= close
            price = pnl = None
            if q is not None:
                price, pnl, fee = _mark(p, q)
                liquidated = pnl - fee <= -p["margin"]
                reason = "liquidation" if liquidated else _exit_reason(p, price)
                if close or reason:
                    # Preserve the observed exit quote on gaps but cap the debit at
                    # the isolated collateral. Entry fees were already paid in cash.
                    if liquidated:
                        fee = min(p["margin"], fee)
                        pnl = fee - p["margin"]
                    db.execute("""UPDATE manual_paper_positions_v1 SET exit_price=?, exit_fee=?,
                               exit_received_at_ms=?, exit_exchange_time_ms=?, closed_at_ms=?, gross=?, reason=?
                               WHERE position_id=? AND closed_at_ms IS NULL""",
                               (price, fee, q["received_at_ms"], q.get("exchange_time_ms"), now, pnl,
                                reason or "close", p["position_id"]))
                    continue
            elif close:
                raise ValueError(_MISSING)
            active.append({**p, "price": price, "unrealized": pnl})
        if close_id is not None and not found:
            raise ValueError("Открытая позиция не найдена.")
        return active

    def _process(self, order, quotes, now, source="manual"):
        payload = _validate(order) if order is not None else None
        db = self.storage._connection
        # A concurrent click cannot double-spend available margin or fill twice.
        with self.storage._lock, db:
            db.execute("BEGIN IMMEDIATE")
            if payload:
                existing = db.execute("SELECT payload FROM manual_paper_requests_v1 WHERE request_id=?",
                                      (order["request_id"],)).fetchone()
                if existing:
                    if existing["payload"] != payload:
                        raise ValueError("Этот идентификатор уже использован для другой заявки.")
                    order = None
            close_id = order["position_id"] if order and order["action"] == "close" else None
            active = self._positions(db, quotes, now, close_id)
            if order:
                if order["action"] == "open":
                    self._open(db, order, quotes, now, source)
                    active = self._positions(db, quotes, now)
                elif order["action"] == "protect":
                    pos = next((p for p in active if p["position_id"] == order["position_id"]), None)
                    if pos is None:
                        # Commit any automatic exits detected above, even if an edit raced a trigger.
                        if not db.execute("SELECT 1 FROM manual_paper_positions_v1 WHERE position_id=?",
                                          (order["position_id"],)).fetchone():
                            raise ValueError("Позиция не найдена.")
                    else:
                        if pos["price"] is None:
                            raise ValueError(_MISSING)
                        leverage = order.get("leverage", pos["leverage"])
                        _check_levels(order, pos["side"], pos["price"], pos["entry_price"], leverage)
                        if leverage != pos["leverage"]:
                            # Reallocate collateral only. Do not trade or change the entry basis.
                            margin = pos["units"] * pos["entry_price"] / leverage
                            if margin > pos["margin"] + self._account(db)["available"]:
                                raise ValueError("Для такого плеча не хватает свободной маржи.")
                            if pos["unrealized"] - pos["price"] * pos["units"] * FEE_RATE <= -margin:
                                raise ValueError("При таком плече позиция будет ликвидирована.")
                            pos.update(margin=margin, leverage=leverage)
                            if pos["market_type"] == "spot":
                                pos["simulated_margin"] = 1
                        pos.update(take_profit=order["take_profit"], stop_loss=order["stop_loss"])
                        db.execute("""UPDATE manual_paper_positions_v1 SET take_profit=?, stop_loss=?,
                                     leverage=?, margin=?, simulated_margin=?
                                     WHERE position_id=? AND closed_at_ms IS NULL""",
                                   (pos["take_profit"], pos["stop_loss"], pos["leverage"], pos["margin"],
                                    pos["simulated_margin"], pos["position_id"]))
                db.execute("INSERT INTO manual_paper_requests_v1 VALUES (?,?)", (order["request_id"], payload))
            result = self._account(db)
            result["source_stats"] = self._source_stats(db)
            history = db.execute("""SELECT *, entry_fee + exit_fee AS fees,
                                     gross - entry_fee - exit_fee AS net
                                     FROM manual_paper_positions_v1 WHERE closed_at_ms IS NOT NULL
                                     ORDER BY closed_at_ms DESC, rowid DESC LIMIT 100""").fetchall()
        equity = unrealized = leverage = None
        if all(p["price"] is not None for p in active):
            unrealized = math.fsum(p["unrealized"] for p in active)
            equity = result["balance"] + unrealized
            exposure = math.fsum(p["units"] * p["price"] for p in active)
            leverage = exposure / equity if equity > 0 else None
        return {**result, "equity": equity, "unrealized": unrealized, "leverage": leverage,
                "positions": active, "history": [dict(row) for row in history]}

    def execute(self, order, quotes, now_ms, *, source="manual"):
        if order is None:
            raise ValueError("Заявка не передана.")
        return self._process(order, quotes, now_ms, source)

    def snapshot(self, quotes, now_ms):
        return self._process(None, quotes, now_ms)

    def open_instrument_ids(self) -> list[str]:
        rows = self.storage.query("""SELECT instrument_id FROM manual_paper_positions_v1
                                   WHERE closed_at_ms IS NULL ORDER BY instrument_id""")
        return [r["instrument_id"] for r in rows]

    def mark(self, quotes, now_ms):
        if not quotes:
            return
        db = self.storage._connection
        with self.storage._lock, db:
            db.execute("BEGIN IMMEDIATE")
            self._positions(db, quotes, now_ms)

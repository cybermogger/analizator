"""One source of fresh, venue-specific quotes for the two virtual portfolios."""
from __future__ import annotations

import math

from src.providers.types import MarketType
from .calendar_feed import BINANCE, HYPERLIQUID


MAX_AGE_MS = 30_000


def calendar_contracts(market, venue):
    """Match the actual market used in replay, never substitute another venue."""
    if venue not in (BINANCE, HYPERLIQUID):
        return {}
    contracts = {}
    for coin in ("BTC", "ETH"):
        symbol = coin + "USDT" if venue == BINANCE else coin
        identity = (("binance", "binance-usdm", MarketType.PERPETUAL, coin, "USDT", symbol)
                    if venue == BINANCE else
                    ("hyperliquid", "hyperliquid", MarketType.PERPETUAL, coin, "USDC", symbol))
        try:
            instrument = market.instruments.resolve_venue(*identity)
        except KeyError:
            continue
        if instrument.active:
            contracts[symbol] = instrument.instrument_id
    return contracts


def fresh_quote(market, instrument_id, now):
    try:
        instrument = market.instruments.get(instrument_id)
    except KeyError:
        return None
    if not instrument.active or instrument.quote not in {"USD", "USDC", "USDT"}:
        return None
    book = market.truth_engine.latest_bbo(instrument_id)
    if book is None:
        return None
    meta = book.metadata
    if (meta.instrument_id != instrument_id or meta.venue != instrument.venue
            or meta.provider != instrument.provider or not 0 < book.bid < book.ask
            or not math.isfinite(book.ask) or not 0 <= now - meta.received_at_ms <= MAX_AGE_MS):
        return None
    stamp = meta.received_at_ms
    if meta.exchange_time_kind == "EXCHANGE_EVENT":
        if not 0 <= now - meta.exchange_timestamp_ms <= MAX_AGE_MS:
            return None
        stamp = min(stamp, meta.exchange_timestamp_ms)
    elif meta.exchange_time_kind != "RECEIVE_TIME_FALLBACK":
        return None
    return dict(instrument_id=instrument_id, base=instrument.base, quote=instrument.quote,
                venue=instrument.venue, market_type=instrument.market_type.value,
                bid=book.bid, ask=book.ask, received_at_ms=meta.received_at_ms,
                exchange_time_ms=meta.exchange_timestamp_ms if meta.exchange_time_kind == "EXCHANGE_EVENT" else None,
                expires_at_ms=stamp + MAX_AGE_MS)


def live_marks(state, market, now):
    """Revalue existing quantities. Never feed indicative prices back into replay."""
    if state.get("status") != "ready" or market is None:
        return state
    ids = calendar_contracts(market, state["venue"])
    quotes = {code: fresh_quote(market, iid, now) for code, iid in ids.items()}
    if len(quotes) != 2 or not all(quotes.values()):
        return state
    prices = {code: (q["bid"] + q["ask"]) / 2 for code, q in quotes.items()}
    live = {}
    for name, book in state["portfolios"].items():
        positions = []
        for pos in book["positions"]:
            price = prices[pos["symbol"]]
            units = pos["units"]
            pnl = units * (price - pos["entry_price"]) if units else 0.
            positions.append(dict(pos, price=price, notional=units * price, unrealized=pnl))
        unrealized = sum(p["unrealized"] for p in positions)
        gross = sum(abs(p["notional"]) for p in positions)
        equity = book["balance"] + unrealized
        for position in positions:
            position["exposure_x"] = abs(position["notional"]) / equity if equity > 0 else None
        live[name] = dict(positions=positions, equity=equity, unrealized=unrealized, gross=gross,
                          net=equity - state["capital"], leverage=gross / equity if equity > 0 else None)
    return dict(state, live=dict(portfolios=live, price_source="mid",
                                received_at_ms=min(q["received_at_ms"] for q in quotes.values()),
                                expires_at_ms=min(q["expires_at_ms"] for q in quotes.values())))


class PaperMarkets:
    """Keep exits available if an open instrument falls out of the rotating watchlist."""

    def __init__(self, market, ledger, calendar):
        self.market = market
        self.ledger = ledger
        self.calendar = calendar

    def pinned_ids(self):
        yield from calendar_contracts(self.market, self.calendar.feed.venue or BINANCE).values()
        if feed := getattr(self.market, "relative_feed", None):
            yield from feed.contracts().values()
        yield from self.ledger.open_instrument_ids()

    def quotes(self, now, *, held_only=False):
        ids = set(self.ledger.open_instrument_ids())
        if not held_only:
            ids.update(x.instrument_id for x in self.market.membership)
            ids.update(self.pinned_ids())
        return {iid: q for iid in sorted(ids) if (q := fresh_quote(self.market, iid, now))}

    def mark(self, now):
        quotes = self.quotes(now, held_only=True)
        if quotes:
            self.ledger.mark(quotes, now)

    def view(self, now, order=None, *, source="manual"):
        quotes = self.quotes(now)
        state = (self.ledger.snapshot(quotes, now) if order is None
                 else self.ledger.execute(order, quotes, now, source=source))
        return dict(state, quotes=list(quotes.values()), as_of_ms=now)

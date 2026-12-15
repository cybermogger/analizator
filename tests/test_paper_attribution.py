"""Offline checks for attribution of closed manual demo trades."""
import json

import pytest

from src.data.storage import SQLiteStorage
from src.paper.manual import ManualPaper
from src.service.portfolio_quotes import PaperMarkets


NOW = 1_800_000_000_000
SYMBOL = "binance-usdm:perpetual:ETH-USDT"
EMPTY = dict(count=0, wins=0, losses=0, breakeven=0, net=0., fees=0., avg_net=0., max_loss=0.)


@pytest.fixture
def account():
    storage = SQLiteStorage(":memory:")
    try:
        yield ManualPaper(storage)
    finally:
        storage.close()


def quote(price):
    return {SYMBOL: dict(instrument_id=SYMBOL, base="ETH", quote="USDT",
                         venue="binance-usdm", market_type="perpetual", bid=price,
                         ask=price, received_at_ms=NOW)}


def entry(key, **overrides):
    return dict(request_id=key, action="open", instrument_id=SYMBOL, side="long",
                margin=100., leverage=1, **overrides)


def test_empty_and_open_trades_exclude_entry_fees_from_closed_stats(account):
    expected = {"total": EMPTY, "by_source": {
        "relative_v1": EMPTY, "trend": EMPTY, "manual": EMPTY, "unknown": EMPTY,
    }}
    assert account.snapshot({}, NOW)["source_stats"] == expected
    opened = account.execute(entry("open"), quote(100.), NOW)
    assert opened["fees"] > 0
    assert opened["source_stats"] == expected
    assert account.snapshot(quote(150.), NOW)["source_stats"] == expected


def test_desk_view_attributes_automatic_exits_to_original_method(account, monkeypatch):
    desk = PaperMarkets(None, account, None)
    prices = iter([100., 110., 110.])
    monkeypatch.setattr(desk, "quotes", lambda now: quote(next(prices)))
    desk.view(NOW, entry("open", take_profit=109.), source="relative_v1")
    closed = desk.view(NOW)
    assert closed["history"][0]["reason"] == "take_profit"
    stats = closed["source_stats"]
    assert stats["total"] == stats["by_source"]["relative_v1"]
    assert stats["total"] == pytest.approx(dict(
        count=1, wins=1, losses=0, breakeven=0, fees=.105, net=9.895, avg_net=9.895, max_loss=0.))
    assert stats["by_source"]["manual"] == EMPTY
    assert desk.view(NOW)["source_stats"] == stats
    json.dumps(stats, allow_nan=False)


def test_net_losses_include_fees_and_retries_do_not_duplicate_closes(account):
    for i, price in enumerate((100.05, 93., 102.)):
        opened = account.execute(entry(f"open-{i}"), quote(100.), NOW, source="trend")
        order = dict(action="close", request_id=f"close-{i}",
                     position_id=opened["positions"][0]["position_id"])
        state = account.execute(order, quote(price), NOW)
        assert account.execute(order, {}, NOW)["source_stats"] == state["source_stats"]
    rows = state["history"]
    assert rows[-1]["gross"] > 0 > rows[-1]["net"]
    stats = state["source_stats"]["by_source"]["trend"]
    assert (stats["count"], stats["wins"], stats["losses"], stats["breakeven"]) == (3, 1, 2, 0)
    assert stats["net"] == pytest.approx(sum(p["net"] for p in rows))
    assert stats["fees"] == pytest.approx(sum(p["fees"] for p in rows))
    assert stats["avg_net"] == pytest.approx(stats["net"] / 3)
    assert stats["max_loss"] == pytest.approx(min(p["net"] for p in rows))


def test_full_history_and_legacy_sources_are_not_inferred_from_instrument(account):
    # Exact binary fractions give an unambiguous break-even after both fees.
    records = [(None, -.75), ("", .25), ("unsupported", 1.25)] + [("manual", .75)] * 100
    account.storage.executemany("""
        INSERT INTO manual_paper_positions_v1 (
            position_id, instrument_id, base, quote, venue, market_type, side,
            margin, leverage, units, entry_price, entry_fee, entry_received_at_ms,
            opened_at_ms, exit_fee, closed_at_ms, gross, entry_source
        ) VALUES (?, ?, 'ETH', 'USDT', 'binance-usdm', 'perpetual', 'long',
                  100., 1, 1., 100., .125, 1, 1, .125, ?, ?, ?)
    """, [(str(i), SYMBOL, NOW + i, gross, source) for i, (source, gross) in enumerate(records)])
    state = account.snapshot({}, NOW + len(records))
    assert len(state["history"]) == 100
    assert all(p["entry_source"] == "manual" for p in state["history"])
    stats = state["source_stats"]
    assert stats["by_source"]["unknown"] == dict(
        count=3, wins=1, losses=1, breakeven=1, fees=.75, net=0., avg_net=0., max_loss=-1.)
    assert stats["by_source"]["manual"]["count"] == 100
    assert stats["total"] == pytest.approx(dict(
        count=103, wins=101, losses=1, breakeven=1, fees=25.75, net=50., avg_net=50./103, max_loss=-1.))
    assert stats["total"]["net"] == pytest.approx(state["realized_net"])

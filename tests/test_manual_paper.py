import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.data.storage import SQLiteStorage
from src.paper.manual import ManualPaper


NOW = 1_800_000_000_000
BTC = "binance:perpetual:BTC-USDT"
ETH = "hyperliquid:perpetual:ETH-USDC"
SPOT = "coinbase:spot:BTC-USD"


@pytest.fixture
def account(tmp_path):
    storage = SQLiteStorage(tmp_path / "test.sqlite")
    try:
        yield ManualPaper(storage)
    finally:
        storage.close()


def quote(iid=BTC, bid=99., ask=100., **changes):
    venue, kind, pair = iid.split(":")
    base, currency = pair.split("-")
    q = dict(instrument_id=iid, base=base, quote=currency, market_type=kind,
             venue=venue, bid=bid, ask=ask, received_at_ms=NOW)
    return {iid: {**q, **changes}}


def entry(**changes):
    return {**dict(request_id="first", action="open", instrument_id=BTC, side="long",
                   leverage=2, margin=100.), **changes}


def closing(result):
    return dict(request_id="second", action="close", position_id=result["positions"][0]["position_id"])


def check(state):
    json.dumps(state, allow_nan=False)
    assert state["balance"] == pytest.approx(state["capital"] + state["realized_net"])
    assert state["realized_net"] == pytest.approx(
        state["realized_profit"] + state["realized_loss"] - state["fees"])
    assert state["balance"] == pytest.approx(state["available"] + state["margin"])
    assert state["realized_net"] == pytest.approx(
        sum(p["net"] for p in state["history"]) - sum(p["entry_fee"] for p in state["positions"]))
    if state["equity"] is not None:
        assert state["equity"] == pytest.approx(state["balance"] + state["unrealized"])
        assert state["unrealized"] == pytest.approx(sum(p["unrealized"] for p in state["positions"]))


def test_fills_and_costs_survive_restart_and_idempotent_retries(tmp_path):
    path = tmp_path / "durable.sqlite"
    storage = SQLiteStorage(path)
    try:
        account = ManualPaper(storage)
        assert account.snapshot({}, NOW)["balance"] == 1000
        state = account.execute(entry(), quote(), NOW)
        check(state)
        assert state["fees"] == pytest.approx(.1)
        assert state["available"] == pytest.approx(899.9)
        assert state["equity"] == pytest.approx(997.9)
        assert state["leverage"] == pytest.approx(198 / 997.9)
        p = state["positions"][0]
        assert (p["units"], p["entry_price"], p["price"], p["unrealized"]) == (2, 100, 99, -2)
    finally:
        storage.close()
    storage = SQLiteStorage(path)
    try:
        account = ManualPaper(storage)
        assert account.open_instrument_ids() == [BTC]
        assert account.execute(entry(margin=100), quote(), NOW) == state
        with pytest.raises(ValueError):
            account.execute(entry(margin=101), quote(), NOW)
        with pytest.raises(ValueError):
            account.execute(entry(request_id="different"), quote(), NOW)
        result = account.execute(closing(state), quote(bid=110, ask=112), NOW)
        check(result)
        assert result["realized_profit"] == 20
        assert result["fees"] == pytest.approx(.21)
        assert result["available"] == pytest.approx(1019.79)
        assert result["history"][0]["exit_price"] == 110
        assert result["history"][0]["reason"] == "close"
        assert result["history"][0]["net"] == pytest.approx(19.79)
        assert account.execute(closing(state), {}, NOW) == result
        assert account.execute(entry(), {}, NOW) == result
        assert not account.open_instrument_ids()
    finally:
        storage.close()


def test_short_and_spot_on_other_venue_with_missing_mark(account):
    state = account.execute(entry(side="short", leverage=5), quote(bid=100., ask=101.), NOW)
    check(state)
    assert state["positions"][0]["units"] == 5
    assert state["positions"][0]["entry_price"] == 100
    assert state["positions"][0]["price"] == 101
    assert state["unrealized"] == -5
    result = account.execute(entry(instrument_id=SPOT, request_id="spot", leverage=1), quote(SPOT), NOW)
    check(result)
    assert result["equity"] is result["leverage"] is result["unrealized"] is None
    current, missing = result["positions"]
    assert current["instrument_id"] == SPOT and current["unrealized"] == -1
    assert missing["instrument_id"] == BTC and missing["price"] is missing["unrealized"] is None
    assert account.open_instrument_ids() == [BTC, SPOT]
    with pytest.raises(ValueError):
        account.execute(closing(state), quote(SPOT), NOW)
    result = account.execute(closing(state), {**quote(SPOT), **quote(bid=104, ask=105)}, NOW)
    check(result)
    assert result["realized_loss"] == -25
    assert result["history"][0]["exit_price"] == 105
    assert account.open_instrument_ids() == [SPOT]


@pytest.mark.parametrize("bad", [
    dict(received_at_ms=NOW-30_001), dict(received_at_ms=NOW+1), dict(received_at_ms=False),
    dict(exchange_time_ms=NOW-30_001), dict(exchange_time_ms=NOW+1), dict(expires_at_ms=NOW-1),
    dict(bid=0), dict(bid=101), dict(ask=float("nan")), dict(bid=True), dict(ask=float("inf")),
    dict(instrument_id="wrong"), dict(quote="EUR"), dict(market_type="option"), dict(venue=""),
])
def test_invalid_quotes_do_not_change_account(account, bad):
    quotes = quote(**bad)
    with pytest.raises(ValueError):
        account.execute(entry(), quotes, NOW)
    state = account.execute(entry(), quote(), NOW)
    with pytest.raises(ValueError):
        account.execute(closing(state), quotes, NOW)
    assert account.snapshot(quotes, NOW)["equity"] is None
    assert account.snapshot(quote(), NOW) == state


def test_old_quote_or_changed_identity_cannot_close_a_position(account):
    state = account.execute(entry(), quote(), NOW)
    for bad in (dict(received_at_ms=NOW-1), dict(venue="other"), dict(quote="USDC"), dict(base="X")):
        quotes = quote(bid=1, ask=2, **bad)
        account.mark(quotes, NOW)
        with pytest.raises(ValueError):
            account.execute(closing(state), quotes, NOW)
    assert account.snapshot(quote(), NOW) == state


def test_exchange_and_receive_times_are_saved_separately(account):
    p = account.execute(entry(), quote(exchange_time_ms=NOW-1000), NOW)
    with pytest.raises(ValueError):
        account.execute(closing(p), quote(exchange_time_ms=NOW-2000), NOW+1)
    history = account.execute(closing(p), quote(exchange_time_ms=NOW-500), NOW+2)["history"][0]
    assert history["entry_exchange_time_ms"] == NOW-1000
    assert history["exit_exchange_time_ms"] == NOW-500
    assert history["entry_received_at_ms"] == history["exit_received_at_ms"] == NOW
    assert history["closed_at_ms"] == NOW+2


@pytest.mark.parametrize("method", ["mark", "snapshot", "execute"])
@pytest.mark.parametrize(("side", "bid", "ask"), [("long", 1, 2), ("short", 220, 221)])
def test_isolated_liquidation_never_spends_other_collateral(account, method, side, bid, ask):
    initial = account.execute(entry(side=side), quote(), NOW)
    gap = quote(bid=bid, ask=ask)
    if method == "execute":
        account.execute(closing(initial), gap, NOW)
    else:
        getattr(account, method)(gap, NOW)
    result = account.snapshot(quote(), NOW)
    check(result)
    assert not result["positions"]
    assert result["history"][0]["reason"] == "liquidation"
    assert result["available"] == pytest.approx(initial["available"])
    assert result["history"][0]["net"] == pytest.approx(-100.1)


@pytest.mark.parametrize("bad", [
    dict(leverage=0), dict(leverage=21), dict(leverage=True), dict(side="buy"), dict(leverage=1.5),
    dict(margin=float("nan")), dict(margin=float("inf")), dict(margin=0), dict(margin=-1),
    dict(margin=True), dict(margin=1000), dict(price=12), dict(request_id=" "), dict(request_id=[]),
    dict(action="replace"), dict(instrument_id=SPOT, leverage=2),
    dict(instrument_id=SPOT, leverage=1, side="short"),
])
def test_invalid_order_or_insufficient_funds(account, bad):
    with pytest.raises(ValueError):
        account.execute(entry(**bad), {**quote(), **quote(SPOT)}, NOW)
    assert account.snapshot({}, NOW)["available"] == 1000


def test_concurrent_entries_cannot_overspend(account):
    def attempt(symbol):
        try:
            account.execute(entry(request_id=symbol, instrument_id=symbol, margin=600),
                            quote(symbol), NOW)
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(attempt, (BTC, ETH))) == 1
    result = account.snapshot({**quote(), **quote(ETH)}, NOW)
    assert len(result["positions"]) == 1
    assert result["available"] == pytest.approx(399.4)
    check(result)


@pytest.mark.parametrize("side,bid,ask,reason,fill", [
    ("long", 110., 111., "take_profit", 110.),
    ("long", 89., 90., "stop_loss", 89.),
    ("short", 89., 90., "take_profit", 90.),
    ("short", 110., 111., "stop_loss", 111.),
    ("short", 160., 161., "liquidation", 161.),
])
def test_brackets_use_executable_side_on_next_mark(account, side, bid, ask, reason, fill):
    tp, sl = (110., 90.) if side == "long" else (90., 110.)
    state = account.execute(entry(side=side, take_profit=tp, stop_loss=sl), quote(), NOW)
    account = ManualPaper(account.storage)
    account.mark(quote(bid=bid, ask=ask), NOW + 31000)
    assert account.open_instrument_ids() == [BTC]
    new = quote(bid=bid, ask=ask, received_at_ms=NOW+32000)
    account.mark(new, NOW+32000)
    account.mark(new, NOW+33000)
    final = account.snapshot(new, NOW+33000)
    row, = final["history"]
    assert row["exit_price"] == fill and row["reason"] == reason
    assert row["position_id"] == state["positions"][0]["position_id"]
    assert final["balance"] == pytest.approx(1000 + row["net"])
    check(final)


@pytest.mark.parametrize("kwargs", [
    dict(stop_loss=99), dict(take_profit=100), dict(stop_loss=True),
    dict(side="short", stop_loss=99), dict(side="short", take_profit=102),
    dict(take_profit=float("nan")), dict(stop_loss=-1), dict(simulated_margin=1),
])
def test_invalid_protection_rejected(account, kwargs):
    with pytest.raises(ValueError):
        account.execute(entry(**kwargs), quote(), NOW)
    assert not account.open_instrument_ids()


def test_simulated_spot_short_and_edit_protection(account):
    order = entry(side="short", instrument_id=SPOT, leverage=20,
                  simulated_margin=True, take_profit=90., stop_loss=102.)
    p, = account.execute(order, quote(SPOT), NOW)["positions"]
    assert p["simulated_margin"] and p["leverage"] == 20
    edit = dict(action="protect", position_id=p["position_id"], request_id="edit",
                take_profit=None, stop_loss=98.)
    move = quote(SPOT, bid=96., ask=97.)
    with pytest.raises(ValueError):
        account.execute(dict(edit, stop_loss=95.), move, NOW)
    account.execute(edit, move, NOW)
    p, = account.execute(edit, move, NOW)["positions"]
    assert p["stop_loss"] == 98. and p["take_profit"] is None
    final = account.snapshot(quote(SPOT, bid=97., ask=98.), NOW)
    assert final["history"][0]["reason"] == "stop_loss"
    assert final["balance"] > 1000


def test_adjust_leverage_preserves_entry_quantity_and_balance(account):
    opened = account.execute(entry(margin=300., leverage=4), quote(), NOW)
    p, = opened["positions"]
    edit = dict(action="protect", position_id=p["position_id"], request_id="change",
                leverage=10, stop_loss=95., take_profit=108.)
    for bad in (dict(leverage=1), dict(leverage=21), dict(leverage=True),
                dict(leverage=20), dict(stop_loss=89.)):
        with pytest.raises(ValueError):
            account.execute({**edit, **bad}, quote(), NOW)
    with pytest.raises(ValueError):
        account.execute(dict(edit, stop_loss=None), quote(bid=89., ask=90.), NOW)
    changed = account.execute(edit, quote(), NOW)
    assert changed["balance"] == opened["balance"]
    assert changed["available"] == pytest.approx(opened["available"] + 180.)
    assert changed["margin"] == 120.
    assert not changed["history"]
    pos, = changed["positions"]
    assert pos["leverage"] == 10 and pos["stop_loss"] == 95.
    for key in ("entry_price", "units", "entry_fee", "opened_at_ms", "position_id"):
        assert pos[key] == p[key]
    assert account.execute(edit, quote(), NOW) == changed

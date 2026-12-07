"""AlpacaBroker against a fake Alpaca server on httpx's mock transport (no network)."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import numpy as np
import pytest

from arjuna.execution.alpaca import KEY_ENV, PAPER_URL, SECRET_ENV, AlpacaBroker, qty_text
from arjuna.execution.broker import (
    BrokerError,
    DuplicateOrderError,
    Fill,
    Order,
    OrderRejectedError,
    Position,
    Side,
)
from arjuna.risk.kill_switch import InMemoryKillSwitchStore, KillSwitch, KillSwitchEngagedError
from tests.unit.broker_helpers import open_switch

KEY, SECRET = "test-key-not-real", "test-secret-not-real"
ACCOUNT = {"status": "ACTIVE", "currency": "USD", "cash": "40000.5", "trading_blocked": False}


def position(symbol: str, qty: str, price: str, side: str = "long") -> dict[str, Any]:
    return {"symbol": symbol, "qty": qty, "current_price": price, "side": side}


def asset(symbol: str, **changes: Any) -> dict[str, Any]:
    return {"symbol": symbol, "status": "active", "tradable": True, "fractionable": True, **changes}


@dataclass
class FakeAlpaca:
    """Just enough of Alpaca's trading API. Orders fill at once unless ``fill`` says not."""

    account: dict[str, Any] = field(default_factory=lambda: dict(ACCOUNT))
    positions: list[dict[str, Any]] = field(default_factory=list)
    assets: dict[str, dict[str, Any]] = field(default_factory=dict)
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    fill: bool = True
    refuse: tuple[int, dict[str, Any]] | None = None
    """Reply to the next new order with this status and body, and store nothing."""
    requests: list[httpx.Request] = field(default_factory=list)

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if (
            req.headers.get("APCA-API-KEY-ID") != KEY
            or req.headers.get("APCA-API-SECRET-KEY") != SECRET
        ):
            return httpx.Response(401, json={"message": "unauthorized."})
        path = req.url.path
        if path == "/v2/account":
            return httpx.Response(200, json=self.account)
        if path == "/v2/positions":
            return httpx.Response(200, json=self.positions)
        if path.startswith("/v2/assets/"):
            symbol = path.removeprefix("/v2/assets/")
            if symbol not in self.assets:
                return httpx.Response(404, json={"message": "asset not found"})
            return httpx.Response(200, json=self.assets[symbol])
        if path == "/v2/orders:by_client_order_id":
            order = self.orders.get(req.url.params["client_order_id"])
            if order is None:
                return httpx.Response(404, json={"code": 40410000, "message": "order not found"})
            return httpx.Response(200, json=order)
        if path == "/v2/orders" and req.method == "POST":
            return self._new_order(json.loads(req.content))
        return httpx.Response(500, text="no such route in the fake")

    def _new_order(self, body: dict[str, Any]) -> httpx.Response:
        cid = body["client_order_id"]
        if cid in self.orders:
            return httpx.Response(
                422, json={"code": 40010001, "message": "client_order_id must be unique"}
            )
        if self.refuse is not None:
            status, reply = self.refuse
            self.refuse = None
            return httpx.Response(status, json=reply)
        price = 100.0
        qty = float(body["qty"]) if "qty" in body else float(body["notional"]) / price
        order = {
            **body,
            "symbol": body["symbol"],
            "status": "filled" if self.fill else "accepted",
            "filled_qty": str(qty) if self.fill else "0",
            "filled_avg_price": str(price) if self.fill else None,
            "filled_at": "2026-12-08T14:31:02.123456789Z" if self.fill else None,
            "updated_at": "2026-12-08T14:31:02.5Z",
        }
        self.orders[cid] = order
        return httpx.Response(200, json=order)


def broker(fake: FakeAlpaca, switch: KillSwitch | None = None) -> AlpacaBroker:
    client = httpx.Client(base_url=PAPER_URL, transport=httpx.MockTransport(fake.handler))
    return AlpacaBroker(switch or open_switch(), api_key=KEY, secret_key=SECRET, client=client)


def buy(symbol: str = "SPY", notional: float = 1234.5) -> Order:
    return Order(f"paper-20261208-{symbol}", symbol, Side.BUY, notional=notional)


# ------------------------------------------------------------------ account


def test_account_reads_cash_and_long_positions() -> None:
    fake = FakeAlpaca(positions=[position("TLT", "3.5", "90.1"), position("GLD", "10", "200")])
    snapshot = broker(fake).account()
    assert snapshot.cash == 40_000.5
    assert snapshot.positions == (Position("GLD", 10.0, 200.0), Position("TLT", 3.5, 90.1))
    assert snapshot.nav == pytest.approx(40_000.5 + 2_000 + 315.35)
    assert [r.url.path for r in fake.requests] == ["/v2/account", "/v2/positions"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"status": "ACCOUNT_CLOSED"}, "status is 'ACCOUNT_CLOSED'"),
        ({"trading_blocked": True}, "trading_blocked is set"),
        ({"account_blocked": True}, "account_blocked is set"),
        ({"currency": "GBP"}, "currency is 'GBP'"),
    ],
)
def test_an_account_that_cannot_trade_is_an_error(changes: dict[str, Any], message: str) -> None:
    fake = FakeAlpaca(account={**ACCOUNT, **changes})
    with pytest.raises(BrokerError, match=message):
        broker(fake).account()


def test_a_short_position_is_an_error() -> None:
    fake = FakeAlpaca(positions=[position("SPY", "-2", "500", side="short")])
    with pytest.raises(BrokerError, match=r"SPY: a short position of -2\.0 shares"):
        broker(fake).account()


@pytest.mark.parametrize(
    "row",
    [
        {"symbol": "SPY", "qty": "1", "side": "long"},  # no current_price
        {"symbol": "SPY", "qty": "lots", "current_price": "1", "side": "long"},
        {"qty": "1", "current_price": "1", "side": "long"},  # no symbol
    ],
)
def test_a_malformed_position_is_an_error(row: dict[str, Any]) -> None:
    with pytest.raises(BrokerError):
        broker(FakeAlpaca(positions=[row])).account()


def test_wrong_keys_are_an_error_that_does_not_show_them() -> None:
    fake = FakeAlpaca()
    client = httpx.Client(base_url=PAPER_URL, transport=httpx.MockTransport(fake.handler))
    wrong = AlpacaBroker(open_switch(), api_key="wrong", secret_key="also-wrong", client=client)
    with pytest.raises(BrokerError, match="refused the keys") as raised:
        wrong.account()
    assert "wrong" not in str(raised.value)


def test_a_timeout_is_a_broker_error() -> None:
    def hang(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=req)

    client = httpx.Client(base_url=PAPER_URL, transport=httpx.MockTransport(hang))
    stuck = AlpacaBroker(open_switch(), api_key=KEY, secret_key=SECRET, client=client)
    with pytest.raises(BrokerError, match="GET /v2/account failed: ConnectTimeout"):
        stuck.account()


# ------------------------------------------------------------------ orders


def test_a_notional_buy_is_a_day_market_order() -> None:
    fake = FakeAlpaca()
    broker(fake).submit(buy(notional=1234.5))
    (req,) = fake.requests
    assert (req.method, req.url.path) == ("POST", "/v2/orders")
    assert json.loads(req.content) == {
        "symbol": "SPY",
        "side": "buy",
        "type": "market",
        "time_in_force": "day",
        "client_order_id": "paper-20261208-SPY",
        "notional": "1234.50",
    }


def test_an_exit_sells_shares_rounded_down() -> None:
    fake = FakeAlpaca()
    broker(fake).submit(Order("paper-20261208-TLT", "TLT", Side.SELL, qty=2.0000000019))
    body = json.loads(fake.requests[0].content)
    assert body["qty"] == "2.000000001"
    assert "notional" not in body


@pytest.mark.parametrize(
    ("qty", "text"),
    [(3.5, "3.500000000"), (0.1 + 0.2, "0.300000000"), (1e-5, "0.000010000"), (7.0, "7.000000000")],
)
def test_qty_text(qty: float, text: str) -> None:
    assert qty_text(qty) == text


def test_qty_text_takes_numpy_floats() -> None:
    assert qty_text(np.float64(3.0) * np.float64(0.625)) == "1.875000000"


def test_a_qty_below_alpacas_precision_is_refused() -> None:
    with pytest.raises(OrderRejectedError, match="rounds to 0"):
        qty_text(4e-10)


def test_the_kill_switch_stops_an_order_before_any_request() -> None:
    fake = FakeAlpaca()
    engaged = KillSwitch(InMemoryKillSwitchStore())  # never set: engaged
    with pytest.raises(KillSwitchEngagedError):
        broker(fake, engaged).submit(buy())
    assert fake.requests == []


def test_a_reused_id_is_a_duplicate() -> None:
    fake = FakeAlpaca()
    alpaca = broker(fake)
    alpaca.submit(buy())
    with pytest.raises(DuplicateOrderError, match="already has an order paper-20261208-SPY"):
        alpaca.submit(buy())


def test_a_refusal_is_a_duplicate_whenever_the_id_exists_whatever_it_says() -> None:
    """The duplicate check doesn't depend on Alpaca's wording: it looks the id up."""
    fake = FakeAlpaca()
    fake.orders["paper-20261208-SPY"] = {"status": "filled"}

    def reworded(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(422, json={"message": "something new"})
        return fake.handler(req)

    client = httpx.Client(base_url=PAPER_URL, transport=httpx.MockTransport(reworded))
    alpaca = AlpacaBroker(open_switch(), api_key=KEY, secret_key=SECRET, client=client)
    with pytest.raises(DuplicateOrderError, match="something new"):
        alpaca.submit(buy())


def test_a_refused_order_is_rejected_with_alpacas_reason() -> None:
    fake = FakeAlpaca(refuse=(403, {"code": 40310000, "message": "insufficient buying power"}))
    with pytest.raises(OrderRejectedError, match="HTTP 403\\): insufficient buying power") as e:
        broker(fake).submit(buy())
    assert not isinstance(e.value, DuplicateOrderError)
    assert fake.orders == {}


def test_an_order_alpaca_holds_as_rejected_is_a_refusal_not_a_duplicate() -> None:
    """If Alpaca kept a refused order under its id, it must still halt the run, not pass as
    already sent."""
    fake = FakeAlpaca(refuse=(403, {"message": "insufficient buying power"}))
    fake.orders["paper-20261208-SPY"] = {"status": "rejected"}
    with pytest.raises(OrderRejectedError, match="holds an order with this id as rejected") as e:
        broker(fake).submit(buy())
    assert not isinstance(e.value, DuplicateOrderError)


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_server_error_or_rate_limit_is_not_a_refusal(status: int) -> None:
    """The order may or may not have arrived: the runner halts and a retry is safe."""
    fake = FakeAlpaca(refuse=(status, {"message": "busy"}))
    with pytest.raises(BrokerError):
        broker(fake).submit(buy())


# ------------------------------------------------------------------ fills and status


def test_fills_reads_filled_orders_and_leaves_out_unknown_and_unfilled_ones() -> None:
    fake = FakeAlpaca()
    alpaca = broker(fake)
    alpaca.submit(buy("SPY", 500.0))
    fake.fill = False
    alpaca.submit(buy("GLD", 300.0))
    fills = alpaca.fills(["paper-20261208-SPY", "never-sent", "paper-20261208-GLD"])
    assert fills == [
        Fill(
            "paper-20261208-SPY",
            "SPY",
            Side.BUY,
            5.0,
            100.0,
            dt.datetime(2026, 12, 8, 14, 31, 2, 123456, tzinfo=dt.UTC),
        )
    ]
    lookup = fake.requests[-1]
    assert lookup.url.path == "/v2/orders:by_client_order_id"
    assert lookup.url.params["client_order_id"] == "paper-20261208-GLD"


def test_a_partial_fill_counts_what_has_filled_so_far() -> None:
    fake = FakeAlpaca()
    fake.orders["paper-20261208-SPY"] = {
        "symbol": "SPY",
        "side": "sell",
        "status": "partially_filled",
        "filled_qty": "1.25",
        "filled_avg_price": "501.5",
        "filled_at": None,
        "updated_at": "2026-12-08T14:31:09Z",
    }
    (fill,) = broker(fake).fills(["paper-20261208-SPY"])
    assert (fill.side, fill.qty, fill.price) == (Side.SELL, 1.25, 501.5)
    assert fill.filled_at == dt.datetime(2026, 12, 8, 14, 31, 9, tzinfo=dt.UTC)


@pytest.mark.parametrize(
    ("status", "open_"),
    [
        ("new", True),
        ("accepted", True),
        ("pending_new", True),
        ("partially_filled", True),
        ("filled", False),
        ("canceled", False),
        ("expired", False),
        ("rejected", False),
        ("done_for_day", False),
    ],
)
def test_unfinished(status: str, open_: bool) -> None:
    fake = FakeAlpaca()
    fake.orders["a"] = {"status": status}
    assert broker(fake).unfinished(["a", "never-sent"]) == (["a"] if open_ else [])


# ------------------------------------------------------------------ symbols


def test_untradable_names_each_problem() -> None:
    fake = FakeAlpaca(
        assets={
            "SPY": asset("SPY"),
            "BRK.B": asset("BRK.B", fractionable=False),
            "OLD": asset("OLD", status="inactive", tradable=False),
        }
    )
    assert broker(fake).untradable(["SPY", "BRK.B", "OLD", "NOPE"]) == {
        "BRK.B": "not fractionable (orders are fractional, ADR 0003)",
        "OLD": "status is 'inactive', not tradable",
        "NOPE": "Alpaca doesn't know this symbol",
    }


# ------------------------------------------------------------------ keys


def test_keys_come_from_the_environment_and_are_never_shown() -> None:
    made = AlpacaBroker.paper_from_env(open_switch(), {KEY_ENV: KEY, SECRET_ENV: SECRET})
    assert KEY not in repr(made)
    assert SECRET not in repr(made)
    made.close()


@pytest.mark.parametrize(
    ("environ", "missing"),
    [
        ({}, f"{KEY_ENV} and {SECRET_ENV} not set"),
        ({KEY_ENV: KEY}, f"{SECRET_ENV} not set"),
        ({KEY_ENV: KEY, SECRET_ENV: ""}, f"{SECRET_ENV} not set"),
    ],
)
def test_missing_keys_are_named(environ: dict[str, str], missing: str) -> None:
    with pytest.raises(BrokerError, match=missing):
        AlpacaBroker.paper_from_env(open_switch(), environ)


def test_unit_tests_never_see_real_keys() -> None:
    """tests/unit/conftest.py scrubs them, even under `uv run --env-file .env pytest`."""
    import os

    assert KEY_ENV not in os.environ
    assert SECRET_ENV not in os.environ

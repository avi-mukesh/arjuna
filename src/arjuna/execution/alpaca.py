"""Alpaca paper broker over its REST API (ADR 0018).

Five calls, each with a timeout:

* ``GET /v2/account`` and ``GET /v2/positions``: the account snapshot,
* ``POST /v2/orders``: a fractional market order, ``time_in_force=day`` (ADR 0003),
* ``GET /v2/orders:by_client_order_id``: one order's status and fills,
* ``GET /v2/assets/{symbol}``: whether a symbol is active, tradable and fractionable.

Only the **paper** endpoint is known here. The live one comes in Phase 8, with Avi's approval.

The keys come from ``ALPACA_PAPER_API_KEY`` and ``ALPACA_PAPER_SECRET_KEY``. They are sent only
in request headers and never appear in logs, errors or ``repr``.

A refused order is told apart from a reused id by looking the id up: if Alpaca already has an
order with it, the order was sent before (``DuplicateOrderError``), whatever the refusal said.
Unless Alpaca holds that order as ``rejected``: then it's a refusal, and the run halts.
"""

from __future__ import annotations

import datetime as dt
import math
import os
from collections.abc import Iterable, Mapping
from decimal import ROUND_DOWN, Decimal
from typing import Any
from urllib.parse import quote

import httpx
import pandas as pd

from arjuna.execution.broker import (
    AccountSnapshot,
    Broker,
    BrokerError,
    DuplicateOrderError,
    Fill,
    Order,
    OrderRejectedError,
    Position,
    Side,
)
from arjuna.risk.kill_switch import KillSwitch

PAPER_URL = "https://paper-api.alpaca.markets"
KEY_ENV = "ALPACA_PAPER_API_KEY"
SECRET_ENV = "ALPACA_PAPER_SECRET_KEY"
TIMEOUT = httpx.Timeout(15.0)
"""Seconds. A stuck connection fails the call instead of hanging the run."""
FINISHED = frozenset(
    {"filled", "canceled", "expired", "replaced", "rejected", "done_for_day", "calculated"}
)
"""Order statuses after which no more shares fill today."""
QTY_STEP = Decimal("0.000000001")
"""Alpaca takes fractional quantities to 9 decimal places."""


def _num(row: Mapping[str, Any], key: str, what: str) -> float:
    value = row.get(key)
    if value is None:
        raise BrokerError(f"Alpaca's {what} has no {key}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise BrokerError(f"Alpaca's {what} has a {key} that isn't a number: {value!r}") from None
    if not math.isfinite(number):
        raise BrokerError(f"Alpaca's {what} has a {key} of {value!r}")
    return number


def _time(value: Any) -> dt.datetime:
    """Alpaca's timestamps (RFC 3339, sometimes with nanoseconds) as UTC datetimes."""
    stamp = pd.Timestamp(str(value))
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    return stamp.tz_convert("UTC").floor("us").to_pydatetime()


def qty_text(qty: float) -> str:
    """Shares for an order: rounded *down* to 9 decimals, so an exit never sells more than is
    held."""
    # float() first: numpy 2 writes repr(np.float64(1.5)) as "np.float64(1.5)".
    text = format(Decimal(repr(float(qty))).quantize(QTY_STEP, rounding=ROUND_DOWN), "f")
    if Decimal(text) <= 0:
        raise OrderRejectedError(f"{qty} shares rounds to 0 at Alpaca's 9 decimal places")
    return text


def _message(resp: httpx.Response) -> str:
    """Alpaca's reason for an error reply: its ``message`` field, else the start of the body."""
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200] or "(no reason given)"
    if isinstance(body, dict) and "message" in body:
        return str(body["message"])
    return str(body)[:200]


class AlpacaBroker(Broker):
    """``Broker`` for an Alpaca paper account."""

    def __init__(
        self,
        kill_switch: KillSwitch,
        *,
        api_key: str,
        secret_key: str,
        client: httpx.Client | None = None,
    ) -> None:
        super().__init__(kill_switch)
        if not api_key or not secret_key:
            raise BrokerError(f"empty Alpaca key; set {KEY_ENV} and {SECRET_ENV}")
        self._headers = {"APCA-API-KEY-ID": api_key, "APCA-API-SECRET-KEY": secret_key}
        self._owns_client = client is None
        self._client = (
            client if client is not None else httpx.Client(base_url=PAPER_URL, timeout=TIMEOUT)
        )

    @classmethod
    def paper_from_env(
        cls, kill_switch: KillSwitch, environ: Mapping[str, str] | None = None
    ) -> AlpacaBroker:
        env = os.environ if environ is None else environ
        missing = [name for name in (KEY_ENV, SECRET_ENV) if not env.get(name)]
        if missing:
            raise BrokerError(
                f"{' and '.join(missing)} not set. Put the paper keys in .env and run with "
                "`uv run --env-file .env ...`."
            )
        return cls(kill_switch, api_key=env[KEY_ENV], secret_key=env[SECRET_ENV])

    def __repr__(self) -> str:
        return "AlpacaBroker(paper, keys=<redacted>)"

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # ------------------------------------------------------------------ the Broker interface

    def account(self) -> AccountSnapshot:
        acct = self._get_json("/v2/account", "account")
        if not isinstance(acct, dict):
            raise BrokerError("Alpaca's account reply isn't a JSON object")
        problems = []
        if acct.get("status") != "ACTIVE":
            problems.append(f"status is {acct.get('status')!r}, not 'ACTIVE'")
        problems += [
            f"{flag} is set" for flag in ("trading_blocked", "account_blocked") if acct.get(flag)
        ]
        if acct.get("currency", "USD") != "USD":
            problems.append(f"currency is {acct.get('currency')!r}, not 'USD'")
        if problems:
            raise BrokerError("the Alpaca account can't trade: " + "; ".join(problems))
        cash = _num(acct, "cash", "account")

        rows = self._get_json("/v2/positions", "positions")
        if not isinstance(rows, list):
            raise BrokerError("Alpaca's positions reply isn't a JSON list")
        positions = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("symbol"):
                raise BrokerError(f"Alpaca sent a position without a symbol: {row!r}"[:200])
            symbol = str(row["symbol"])
            what = f"position in {symbol}"
            qty = _num(row, "qty", what)
            if row.get("side") != "long" or qty <= 0:
                raise BrokerError(
                    f"{symbol}: a {row.get('side')} position of {qty} shares. Arjuna only holds "
                    "long positions (allow_short is false), so a person must look."
                )
            positions.append(Position(symbol, qty, _num(row, "current_price", what)))
        return AccountSnapshot(
            cash=cash, positions=tuple(sorted(positions, key=lambda p: p.symbol))
        )

    def _send(self, order: Order) -> None:
        body: dict[str, str] = {
            "symbol": order.symbol,
            "side": order.side.value,
            "type": "market",
            "time_in_force": "day",
            "client_order_id": order.client_order_id,
        }
        if order.notional is not None:
            body["notional"] = f"{order.notional:.2f}"
        elif order.qty is not None:
            body["qty"] = qty_text(order.qty)
        resp = self._request("POST", "/v2/orders", json=body)
        code = resp.status_code
        if 200 <= code < 300:
            return
        if code == 429:
            raise BrokerError(f"Alpaca's rate limit (HTTP 429) on {order.client_order_id}")
        if 400 <= code < 500:
            reason = _message(resp)
            existing = self._order(order.client_order_id)
            if existing is None:
                raise OrderRejectedError(
                    f"Alpaca refused {order.client_order_id} (HTTP {code}): {reason}"
                )
            if existing.get("status") == "rejected":
                # This refusal, or an earlier attempt's, kept under the id: either way it never
                # traded, and a person should see why rather than the run carrying on.
                raise OrderRejectedError(
                    f"Alpaca refused {order.client_order_id} (HTTP {code}): {reason}; it holds "
                    "an order with this id as rejected"
                )
            raise DuplicateOrderError(
                f"Alpaca already has an order {order.client_order_id} (HTTP {code}: {reason})"
            )
        raise BrokerError(
            f"Alpaca returned HTTP {code} for {order.client_order_id}: it may or may not have "
            "arrived"
        )

    def fills(self, client_order_ids: Iterable[str]) -> list[Fill]:
        out = []
        for cid in client_order_ids:
            order = self._order(cid)
            if order is None:
                continue
            what = f"order {cid}"
            filled = _num(order, "filled_qty", what) if order.get("filled_qty") else 0.0
            if filled <= 0:
                continue
            try:
                side = Side(str(order.get("side")))
            except ValueError:
                raise BrokerError(f"Alpaca's {what} has side {order.get('side')!r}") from None
            when = order.get("filled_at") or order.get("updated_at")
            if not when or not order.get("symbol"):
                raise BrokerError(f"Alpaca's {what} lacks its symbol or fill time")
            out.append(
                Fill(
                    client_order_id=cid,
                    symbol=str(order["symbol"]),
                    side=side,
                    qty=filled,
                    price=_num(order, "filled_avg_price", what),
                    filled_at=_time(when),
                )
            )
        return out

    def unfinished(self, client_order_ids: Iterable[str]) -> list[str]:
        out = []
        for cid in client_order_ids:
            order = self._order(cid)
            if order is not None and order.get("status") not in FINISHED:
                out.append(cid)
        return out

    def untradable(self, symbols: Iterable[str]) -> dict[str, str]:
        out = {}
        for symbol in symbols:
            resp = self._request("GET", f"/v2/assets/{quote(symbol, safe='')}")
            if resp.status_code == 404:
                out[symbol] = "Alpaca doesn't know this symbol"
                continue
            asset = self._json(resp, f"asset {symbol}")
            if not isinstance(asset, dict):
                raise BrokerError(f"Alpaca's asset {symbol} reply isn't a JSON object")
            reasons = []
            if asset.get("status") != "active":
                reasons.append(f"status is {asset.get('status')!r}")
            if not asset.get("tradable"):
                reasons.append("not tradable")
            if not asset.get("fractionable"):
                reasons.append("not fractionable (orders are fractional, ADR 0003)")
            if reasons:
                out[symbol] = ", ".join(reasons)
        return out

    # ------------------------------------------------------------------ HTTP

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        try:
            return self._client.request(
                method, path, params=params, json=json, headers=self._headers
            )
        except httpx.HTTPError as exc:  # timeouts, refused connections, DNS...
            raise BrokerError(f"Alpaca {method} {path} failed: {type(exc).__name__}") from None

    def _json(self, resp: httpx.Response, what: str) -> Any:
        code = resp.status_code
        if code in (401, 403):
            raise BrokerError(
                f"Alpaca refused the keys for the {what} (HTTP {code}); check {KEY_ENV} and "
                f"{SECRET_ENV}"
            )
        if code != 200:
            raise BrokerError(f"Alpaca returned HTTP {code} for the {what}: {_message(resp)}")
        try:
            return resp.json()
        except ValueError:
            raise BrokerError(f"Alpaca's {what} reply isn't JSON") from None

    def _get_json(self, path: str, what: str) -> Any:
        return self._json(self._request("GET", path), what)

    def _order(self, client_order_id: str) -> dict[str, Any] | None:
        """The order with this id, or None if Alpaca has none."""
        resp = self._request(
            "GET",
            "/v2/orders:by_client_order_id",
            params={"client_order_id": client_order_id},
        )
        if resp.status_code == 404:
            return None
        order = self._json(resp, f"order {client_order_id}")
        if not isinstance(order, dict):
            raise BrokerError(f"Alpaca's order {client_order_id} reply isn't a JSON object")
        return order

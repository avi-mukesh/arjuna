"""SimBroker: an in-memory broker for tests and dry runs (ADR 0015).

It behaves like a cash account: market orders fill at once, in full, at the price last given to
``set_prices``. Fractional shares are allowed; margin and shorts are not. Cash is kept in whole
cents, as at a real broker: a sale of shares is credited rounded to the nearest cent.

It refuses what a real broker would refuse, so tests meet those failures before Alpaca does:

* an order for a symbol with no price,
* a buy for more than the cash,
* a sell of more shares than are held (a cash account can't go short),
* a ``client_order_id`` that was already used.

A refused order changes nothing.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable, Iterable, Mapping

from arjuna.execution.broker import (
    QTY_TOLERANCE,
    AccountSnapshot,
    Broker,
    DuplicateOrderError,
    Fill,
    Order,
    OrderRejectedError,
    Position,
    Side,
)
from arjuna.risk.kill_switch import KillSwitch


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _check_price(symbol: str, price: float) -> None:
    if not (math.isfinite(price) and price > 0):
        raise ValueError(f"price for {symbol} must be a positive number, got {price}")


class SimBroker(Broker):
    def __init__(
        self,
        kill_switch: KillSwitch,
        *,
        cash: float,
        positions: Mapping[str, float] | None = None,
        prices: Mapping[str, float] | None = None,
        clock: Callable[[], dt.datetime] = _utc_now,
    ) -> None:
        """``positions`` maps symbol to shares held; ``prices`` to the price per share."""
        super().__init__(kill_switch)
        if not (math.isfinite(cash) and cash >= 0):
            raise ValueError(f"cash must be >= 0 in a cash account, got {cash}")
        if round(cash, 2) != cash:
            raise ValueError(f"cash must be in whole cents, got {cash}")
        self._cash = float(cash)
        self._qty: dict[str, float] = {}
        for symbol, qty in (positions or {}).items():
            if not (math.isfinite(qty) and qty > 0):
                raise ValueError(f"shares of {symbol} must be positive, got {qty}")
            self._qty[symbol] = float(qty)
        self._prices: dict[str, float] = {}
        self.set_prices(prices or {})
        self._clock = clock
        self._fills: dict[str, Fill] = {}

    def set_prices(self, prices: Mapping[str, float]) -> None:
        """Move the market: later fills and ``account()`` use these prices."""
        for symbol, price in prices.items():
            _check_price(symbol, price)
        self._prices.update({s: float(p) for s, p in prices.items()})

    def account(self) -> AccountSnapshot:
        missing = sorted(s for s in self._qty if s not in self._prices)
        if missing:
            raise ValueError(f"no price for held symbols {missing}")
        positions = tuple(Position(s, q, self._prices[s]) for s, q in sorted(self._qty.items()))
        return AccountSnapshot(cash=self._cash, positions=positions)

    def _send(self, order: Order) -> None:
        if order.client_order_id in self._fills:
            raise DuplicateOrderError(f"client_order_id {order.client_order_id!r} was already used")
        price = self._prices.get(order.symbol)
        if price is None:
            raise OrderRejectedError(f"no price for {order.symbol}")
        held = self._qty.get(order.symbol, 0.0)
        qty = order.shares_at(price)

        if order.side is Side.BUY:
            cost = order.notional if order.notional is not None else qty * price
            if cost > self._cash:
                raise OrderRejectedError(
                    f"buying {order.symbol} for {cost:,.2f} needs more than the "
                    f"{self._cash:,.2f} cash (no margin)"
                )
            self._cash = round(self._cash - cost, 2)
            self._qty[order.symbol] = held + qty
        else:
            if qty > held + QTY_TOLERANCE:
                raise OrderRejectedError(
                    f"selling {qty:.6f} shares of {order.symbol} but only {held:.6f} are held "
                    "(a cash account can't go short)"
                )
            qty = min(qty, held)
            proceeds = order.notional if order.notional is not None else qty * price
            self._cash = round(self._cash + proceeds, 2)
            if held - qty > QTY_TOLERANCE:
                self._qty[order.symbol] = held - qty
            else:
                self._qty.pop(order.symbol, None)

        self._fills[order.client_order_id] = Fill(
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            qty=qty,
            price=price,
            filled_at=self._clock(),
        )

    def fills(self, client_order_ids: Iterable[str]) -> list[Fill]:
        return [self._fills[i] for i in client_order_ids if i in self._fills]

    def unfinished(self, client_order_ids: Iterable[str]) -> list[str]:
        """Always none: an accepted order fills at once, in full."""
        return []

    def untradable(self, symbols: Iterable[str]) -> dict[str, str]:
        """A symbol with no price can't be traded here."""
        return {s: "no price" for s in symbols if s not in self._prices}

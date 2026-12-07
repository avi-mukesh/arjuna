"""The broker interface and the objects it trades in (ADR 0015).

The same strategy runs in backtest, paper and live; only the ``Broker`` changes (``SimBroker``
in tests and dry runs, ``AlpacaBroker`` for paper, ADR 0018). Amounts are in the account
currency (USD).

**Every order goes through ``Broker.submit``,** which checks the kill switch first and sends
nothing if it is engaged or the check fails (CLAUDE.md safety rule 5). Subclasses implement
``_send``, which only ``submit`` may call.
"""

from __future__ import annotations

import datetime as dt
import math
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import final

import structlog

from arjuna.risk.kill_switch import KillSwitch, KillSwitchEngagedError

log = structlog.get_logger(__name__)

MAX_CLIENT_ORDER_ID = 48
"""Alpaca's limit on ``client_order_id`` length."""

QTY_TOLERANCE = 1e-9
"""Shares. A difference this small is floating-point noise, not a real oversell or remainder."""


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderRejectedError(RuntimeError):
    """The broker refused an order (no price, not enough cash or shares, a reused id...)."""


class BrokerError(RuntimeError):
    """The broker couldn't be reached, or answered in a way we don't understand. Unlike
    ``OrderRejectedError``, nobody refused anything: an order may or may not have arrived."""


class DuplicateOrderError(OrderRejectedError):
    """The broker already has an order with this ``client_order_id``, so it was sent before.

    The runner counts it as already sent: that is what makes retrying a rebalance safe, since
    a retry builds the same ids (ADR 0016, ADR 0017).
    """


def _positive(name: str, value: float) -> None:
    if not (math.isfinite(value) and value > 0):
        raise ValueError(f"{name} must be a positive number, got {value}")


@dataclass(frozen=True)
class Order:
    """A market order, ``time_in_force=day``, sent a few minutes after the open (ADR 0003).

    Sized one of two ways (give exactly one):

    * ``notional``: a dollar amount in whole cents. The normal case.
    * ``qty``: a number of shares, for **exits** (target 0): all the shares held, or that
      fraction of them when the turnover limit scales the rebalance down (ADR 0014). A dollar
      amount would leave a remainder if the price rose before the fill, or try to sell more
      than is held if it fell.

    ``client_order_id`` is ours, unique per order: the broker refuses a reused one. Built from a
    prefix that stays the same when a rebalance is retried (``rebalance_order_prefix``), it
    stops a retried submit from sending the same order twice.

    ``side`` may be given as ``Side`` or its string value ("buy"/"sell"); it's stored as ``Side``.
    """

    client_order_id: str
    symbol: str
    side: Side
    notional: float | None = None
    qty: float | None = None

    def __post_init__(self) -> None:
        # Code compares with ``side is Side.BUY``: a plain "buy" string would read as a sell.
        object.__setattr__(self, "side", Side(self.side))  # ValueError unless buy or sell
        if not 0 < len(self.client_order_id) <= MAX_CLIENT_ORDER_ID:
            raise ValueError(f"client_order_id must be 1 to {MAX_CLIENT_ORDER_ID} characters")
        if not self.symbol:
            raise ValueError("symbol is empty")
        if (self.notional is None) == (self.qty is None):
            raise ValueError("give exactly one of notional or qty")
        if self.notional is not None:
            _positive("notional", self.notional)
            if round(self.notional, 2) != self.notional:
                raise ValueError(f"notional must be in whole cents, got {self.notional}")
        if self.qty is not None:
            _positive("qty", self.qty)
            if self.side is not Side.SELL:
                raise ValueError("a qty order is only for selling (an exit); buy by notional")

    def shares_at(self, price: float) -> float:
        """Shares this order trades if it fills at ``price``."""
        if self.qty is not None:
            return self.qty
        if self.notional is not None:
            return self.notional / price
        raise AssertionError("unreachable: an Order has a notional or a qty")

    def value_at(self, price: float) -> float:
        """Dollar size if it fills at ``price`` (the notional itself for a dollar order)."""
        if self.notional is not None:
            return self.notional
        return self.shares_at(price) * price


@dataclass(frozen=True)
class Fill:
    """What an order actually traded (one fill per order, at its average price)."""

    client_order_id: str
    symbol: str
    side: Side
    qty: float
    """Shares traded, > 0."""
    price: float
    """Average price per share."""
    filled_at: dt.datetime
    """UTC."""

    def __post_init__(self) -> None:
        object.__setattr__(self, "side", Side(self.side))
        _positive("qty", self.qty)
        _positive("price", self.price)

    @property
    def notional(self) -> float:
        return self.qty * self.price


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: float
    """Shares held. Positive: the account is long/flat (ADR 0013)."""
    price: float
    """Latest price per share."""

    def __post_init__(self) -> None:
        _positive("qty", self.qty)
        _positive("price", self.price)

    @property
    def market_value(self) -> float:
        return self.qty * self.price


@dataclass(frozen=True)
class AccountSnapshot:
    cash: float
    positions: tuple[Position, ...]

    def __post_init__(self) -> None:
        if not math.isfinite(self.cash):
            raise ValueError(f"cash must be finite, got {self.cash}")
        symbols = [p.symbol for p in self.positions]
        if len(set(symbols)) != len(symbols):
            raise ValueError(f"a symbol appears twice in the positions: {symbols}")

    @property
    def nav(self) -> float:
        """Net asset value: cash plus the market value of every position."""
        return self.cash + sum(p.market_value for p in self.positions)

    def weights(self) -> dict[str, float]:
        """Each position's market value as a fraction of NAV."""
        nav = self.nav
        if not nav > 0:
            raise ValueError(f"NAV is {nav:,.2f}: weights need a positive NAV")
        return {p.symbol: p.market_value / nav for p in self.positions}


class Broker(ABC):
    def __init__(self, kill_switch: KillSwitch) -> None:
        self._kill_switch = kill_switch

    @abstractmethod
    def account(self) -> AccountSnapshot:
        """Cash and positions now, at the latest prices."""

    @final
    def submit(self, order: Order) -> None:
        """Send one order, unless the kill switch is engaged or can't be checked.

        Raises ``KillSwitchEngagedError`` (nothing sent) or ``OrderRejectedError`` (the broker
        refused it). The switch is checked before *each* order, so engaging it mid-batch stops
        the rest.
        """
        try:
            engaged = self._kill_switch.is_engaged()
        except Exception as exc:  # is_engaged never raises, but fail closed if it does
            log.error("kill_switch_check_raised", error=repr(exc))
            engaged = True
        if engaged is not False:
            log.warning(
                "order_blocked_by_kill_switch",
                client_order_id=order.client_order_id,
                symbol=order.symbol,
            )
            raise KillSwitchEngagedError(
                f"kill switch engaged: order {order.client_order_id} ({order.symbol}) not sent"
            )
        self._send(order)
        log.info(
            "order_sent",
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side.value,
            notional=order.notional,
            qty=order.qty,
        )

    @abstractmethod
    def _send(self, order: Order) -> None:
        """Send one order to the broker. Only ``submit`` may call this."""

    @abstractmethod
    def fills(self, client_order_ids: Iterable[str]) -> list[Fill]:
        """Fills so far for these orders, in the order given; unfilled ones are left out."""

    @abstractmethod
    def unfinished(self, client_order_ids: Iterable[str]) -> list[str]:
        """Those of these orders that may still fill, in the order given. Filled, cancelled,
        expired and refused orders are finished; ids the broker doesn't know are left out."""

    @abstractmethod
    def untradable(self, symbols: Iterable[str]) -> dict[str, str]:
        """Symbols this broker can't trade the way Arjuna orders them, with the reason.

        Every order is a fractional market order (ADR 0003), so a symbol must be active,
        tradable and fractionable. Checked before any order of a rebalance is sent.
        """

    def close(self) -> None:  # noqa: B027 (optional hook: most brokers hold no connection)
        """Release connections. Nothing to release by default."""

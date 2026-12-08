"""What the live runner keeps between runs, and where (ADR 0017).

Four kinds of record, one set per environment:

* **Plan** for a trade date: the target weights and the symbols the no-trade band chose at the
  decision close. The submit step sizes orders from it after the next open (ADR 0003).
* **Order batch** for a trade date: the orders, written *before* they are sent, so a crash
  mid-send leaves a record of what may have reached the broker.
* **Expected positions**: the shares the account should hold according to Arjuna's own records
  (a baseline plus the fills of its own orders). Reconciliation compares the broker with this.
  It also lists the trade dates whose fills it includes, so applying fills and saving the
  result is one write: a crash can't apply a batch twice.
* **Fills** for a trade date: what the batch's orders actually traded, saved when a run after
  that day's close settles the batch (the next rebalance's plan step). The shortfall report
  compares them with the opening price the backtest assumes (ADR 0019).

Stores: in memory (tests, simulated dry runs), local JSON files (``storage/local.py``), and
DynamoDB on AWS (Phase 5).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

from arjuna.execution.broker import Fill, Order


class StoreError(RuntimeError):
    """A record is missing a field, malformed or unreadable. The runner halts on it."""


@dataclass(frozen=True)
class PlanRecord:
    decision_date: dt.date
    """The session whose close the targets were computed on."""
    trade_date: dt.date
    """The next session: orders are sized and sent after its open."""
    targets: Mapping[str, float]
    """Target weight per symbol, the whole universe."""
    trade: tuple[str, ...]
    """Symbols the band chose to trade, sorted."""
    config_hash: str
    run_id: str
    created_at: dt.datetime


@dataclass(frozen=True)
class OrderBatch:
    trade_date: dt.date
    orders: tuple[Order, ...]


@dataclass(frozen=True)
class ExpectedPositions:
    positions: Mapping[str, float]
    """Shares per symbol; symbols not held are left out."""
    applied: tuple[dt.date, ...]
    """Trade dates whose order fills are included, sorted."""
    updated_at: dt.datetime
    note: str
    """Why it last changed, e.g. "fills of 2026-12-08 applied" or "accepted from the broker"."""


class RunStore(Protocol):
    def load_plan(self, trade_date: dt.date) -> PlanRecord | None: ...

    def save_plan(self, plan: PlanRecord) -> None: ...

    def load_batches(self) -> list[OrderBatch]:
        """Every order batch, oldest trade date first."""
        ...

    def save_batch(self, batch: OrderBatch) -> None:
        """Create or replace the batch for its trade date."""
        ...

    def load_expected(self) -> ExpectedPositions | None:
        """None if no expected positions were ever saved."""
        ...

    def save_expected(self, expected: ExpectedPositions) -> None: ...

    def load_fills(self) -> dict[dt.date, list[Fill]]:
        """Every finished batch's fills, by trade date, oldest first."""
        ...

    def save_fills(self, trade_date: dt.date, fills: list[Fill]) -> None:
        """Create or replace the fills for a trade date."""
        ...


@dataclass
class InMemoryRunStore:
    """For tests and simulated dry runs: nothing outlives the process."""

    plans: dict[dt.date, PlanRecord] = field(default_factory=dict)
    batches: dict[dt.date, OrderBatch] = field(default_factory=dict)
    expected: ExpectedPositions | None = None
    fills: dict[dt.date, list[Fill]] = field(default_factory=dict)

    def load_plan(self, trade_date: dt.date) -> PlanRecord | None:
        return self.plans.get(trade_date)

    def save_plan(self, plan: PlanRecord) -> None:
        self.plans[plan.trade_date] = plan

    def load_batches(self) -> list[OrderBatch]:
        return [self.batches[d] for d in sorted(self.batches)]

    def save_batch(self, batch: OrderBatch) -> None:
        self.batches[batch.trade_date] = batch

    def load_expected(self) -> ExpectedPositions | None:
        return self.expected

    def save_expected(self, expected: ExpectedPositions) -> None:
        self.expected = expected

    def load_fills(self) -> dict[dt.date, list[Fill]]:
        return {d: list(self.fills[d]) for d in sorted(self.fills)}

    def save_fills(self, trade_date: dt.date, fills: list[Fill]) -> None:
        self.fills[trade_date] = list(fills)

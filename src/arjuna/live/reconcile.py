"""Reconciliation: does the broker hold what Arjuna expects? (CLAUDE.md rule 6, ADR 0017,
docs/concepts/reconciliation.md)

Before trading, the runner compares the broker's positions with the expected positions (its
own record: a baseline plus the fills of its own orders). For each symbol the gap is

    |broker shares - expected shares| x price / NAV

and any gap above ``reconcile_tolerance`` halts the run. Shares, not weights, are compared, so
a deposit or withdrawal of cash (which changes every weight) is not a mismatch. A position the
broker doesn't hold at all but the record does is always a mismatch: there's no price to value
the gap, and a vanished position needs a human anyway.

Nothing here trades the difference away. A mismatch means the record or the account is wrong,
and only a person can tell which (``arjuna positions accept`` once they have).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from arjuna.execution.broker import QTY_TOLERANCE, AccountSnapshot, Fill, Side


@dataclass(frozen=True)
class Mismatch:
    symbol: str
    expected_qty: float
    broker_qty: float
    gap: float | None
    """|broker - expected| x price / NAV; None when the broker holds none (no price)."""

    def describe(self) -> str:
        size = "the broker holds none" if self.gap is None else f"gap {self.gap:.4f} of NAV"
        return (
            f"{self.symbol}: expected {self.expected_qty:.6f} shares, broker has "
            f"{self.broker_qty:.6f} ({size})"
        )


def apply_fills(expected: Mapping[str, float], fills: Iterable[Fill]) -> dict[str, float]:
    """Expected shares after these fills: buys add, sells subtract, ~0 is dropped."""
    out = dict(expected)
    for fill in fills:
        sign = 1.0 if fill.side is Side.BUY else -1.0
        out[fill.symbol] = out.get(fill.symbol, 0.0) + sign * fill.qty
    return {s: q for s, q in out.items() if abs(q) > QTY_TOLERANCE}


def reconcile(
    expected: Mapping[str, float], account: AccountSnapshot, tolerance: float
) -> list[Mismatch]:
    """Every symbol whose gap is above ``tolerance`` (a fraction of NAV), sorted by symbol."""
    nav = account.nav
    if not nav > 0:
        raise ValueError(f"cannot reconcile an account with NAV {nav:,.2f}")
    held = {p.symbol: p for p in account.positions}
    out: list[Mismatch] = []
    for symbol in sorted(set(expected) | set(held)):
        want = expected.get(symbol, 0.0)
        position = held.get(symbol)
        if position is None:
            if abs(want) > QTY_TOLERANCE:
                out.append(Mismatch(symbol, want, 0.0, None))
            continue
        gap = abs(position.qty - want) * position.price / nav
        if gap > tolerance:
            out.append(Mismatch(symbol, want, position.qty, gap))
    return out

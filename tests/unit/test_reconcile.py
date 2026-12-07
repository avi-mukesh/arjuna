"""Reconciliation: compare the broker's shares with the expected shares (CLAUDE.md rule 6)."""

from __future__ import annotations

import datetime as dt

import pytest
from hypothesis import given
from hypothesis import strategies as st

from arjuna.execution.broker import Fill, Side
from arjuna.live.reconcile import Mismatch, apply_fills, reconcile
from tests.unit.broker_helpers import account

NOW = dt.datetime(2026, 12, 7, 14, 32, tzinfo=dt.UTC)
TOL = 0.01


def fill(symbol: str, side: Side, qty: float, price: float = 100.0) -> Fill:
    return Fill(f"paper-20261207-{symbol}", symbol, side, qty, price, NOW)


def test_fills_move_the_expected_shares() -> None:
    out = apply_fills(
        {"SPY": 10.0, "TLT": 15.0},
        [fill("SPY", Side.BUY, 2.5), fill("TLT", Side.SELL, 15.0), fill("GLD", Side.BUY, 1.0)],
    )
    assert out == {"SPY": 12.5, "GLD": 1.0}  # TLT fully sold: dropped


def test_matching_shares_are_no_mismatch() -> None:
    assert reconcile({"SPY": 10.0}, account(5_000.0, {"SPY": (10.0, 500.0)}), TOL) == []


def test_the_teaching_example_halts() -> None:
    """Learning log 2026-12-07: 100 SPY expected, 103 held at $500, NAV $100,000.

    Gap = 3 x $500 / $100,000 = 0.015, above the 0.01 tolerance: halt.
    """
    [m] = reconcile({"SPY": 100.0}, account(48_500.0, {"SPY": (103.0, 500.0)}), TOL)
    assert (m.symbol, m.expected_qty, m.broker_qty) == ("SPY", 100.0, 103.0)
    assert m.gap == pytest.approx(0.015)
    assert "gap 0.0150 of NAV" in m.describe()


def test_a_gap_at_the_tolerance_passes_and_above_it_halts() -> None:
    nav_100k = {"TLT": (10.0, 100.0)}
    assert reconcile({"TLT": 20.0}, account(99_000.0, nav_100k), TOL) == []  # gap exactly 0.01
    [m] = reconcile({"TLT": 20.01}, account(99_000.0, nav_100k), TOL)
    assert m.gap == pytest.approx(0.01001)  # 10.01 shares x $100 / $100k


def test_a_position_the_broker_lacks_is_always_a_mismatch() -> None:
    """Even a tiny one: there's no price to value it, and a vanished position needs a human."""
    [m] = reconcile({"GLD": 0.001, "SPY": 1.0}, account(100.0, {"SPY": (1.0, 500.0)}), TOL)
    assert m == Mismatch("GLD", 0.001, 0.0, None)
    assert "the broker holds none" in m.describe()


def test_noise_below_the_share_tolerance_is_ignored() -> None:
    assert reconcile({"GLD": 1e-12}, account(100.0), TOL) == []


def test_mismatches_come_sorted_by_symbol() -> None:
    held = {"SPY": (10.0, 500.0), "AGG": (100.0, 100.0)}
    out = reconcile({"TLT": 5.0}, account(0.0, held), TOL)
    assert [m.symbol for m in out] == ["AGG", "SPY", "TLT"]


def test_an_account_with_no_value_cannot_be_reconciled() -> None:
    with pytest.raises(ValueError, match="NAV"):
        reconcile({}, account(0.0), TOL)


@given(
    shares=st.lists(st.floats(0.01, 1_000.0), min_size=1, max_size=4),
    drift=st.lists(st.floats(-50.0, 50.0), min_size=4, max_size=4),
    cash=st.floats(0.0, 1e6),
    deposit=st.floats(0.0, 1e7),
)
def test_a_deposit_never_creates_a_mismatch(
    shares: list[float], drift: list[float], cash: float, deposit: float
) -> None:
    """Shares are compared, not weights: new cash can only shrink each gap."""
    symbols = ["AAA", "BBB", "CCC", "DDD"][: len(shares)]
    held = {s: (q, 50.0) for s, q in zip(symbols, shares, strict=True)}
    expected = {s: max(q + d, 0.0) for s, q, d in zip(symbols, shares, drift, strict=False)}
    before = {m.symbol for m in reconcile(expected, account(cash + 1.0, held), TOL)}
    after = {m.symbol for m in reconcile(expected, account(cash + 1.0 + deposit, held), TOL)}
    assert after <= before

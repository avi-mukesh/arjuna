"""Real Alpaca *paper* API checks. Skipped unless `uv run --env-file .env pytest -m paper`.

Read-only: they place no orders, so they never disturb the runner's record of the paper
account (an order here would make the next run halt on reconciliation).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from arjuna.config import load_strategy
from arjuna.execution.alpaca import AlpacaBroker
from tests.unit.broker_helpers import open_switch

pytestmark = pytest.mark.paper


@pytest.fixture
def alpaca() -> Iterator[AlpacaBroker]:
    broker = AlpacaBroker.paper_from_env(open_switch())
    yield broker
    broker.close()


def test_the_account_can_be_read(alpaca: AlpacaBroker) -> None:
    account = alpaca.account()
    assert account.nav > 0
    assert all(p.qty > 0 and p.price > 0 for p in account.positions)


def test_every_symbol_in_the_universe_can_be_traded_fractionally(
    alpaca: AlpacaBroker, strategy_path: Path
) -> None:
    """ADR 0003: every order is a fractional market order."""
    symbols = load_strategy(strategy_path).universe.symbols
    assert alpaca.untradable(symbols) == {}


def test_an_unknown_order_id_has_no_fills_and_is_not_open(alpaca: AlpacaBroker) -> None:
    assert alpaca.fills(["arjuna-test-never-sent"]) == []
    assert alpaca.unfinished(["arjuna-test-never-sent"]) == []

"""The runner's records: in memory and as local JSON files (ADR 0017)."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from arjuna.execution.broker import Fill, Order, Side
from arjuna.storage.base import (
    ExpectedPositions,
    InMemoryRunStore,
    OrderBatch,
    PlanRecord,
    RunStore,
    StoreError,
)
from arjuna.storage.local import LocalRunStore

NOW = dt.datetime(2026, 12, 7, 22, 0, tzinfo=dt.UTC)
MON, TUE = dt.date(2026, 12, 7), dt.date(2026, 12, 8)

PLAN = PlanRecord(
    decision_date=MON,
    trade_date=TUE,
    targets={"SPY": 0.25, "TLT": 0.0, "GLD": 0.123456789},
    trade=("GLD", "TLT"),
    config_hash="ab" * 32,
    run_id="r1",
    created_at=NOW,
)
BATCH = OrderBatch(
    TUE,
    (
        Order("paper-20261208-TLT", "TLT", Side.SELL, qty=15.123456789),
        Order("paper-20261208-GLD", "GLD", Side.BUY, notional=12_345.67),
    ),
)
EXPECTED = ExpectedPositions({"GLD": 41.5, "SPY": 3.25}, (MON,), NOW, "fills of 2026-12-07 applied")
FILLS = [
    Fill("paper-20261208-TLT", "TLT", Side.SELL, 15.123456789, 88.4321, NOW),
    Fill("paper-20261208-GLD", "GLD", Side.BUY, 49.987654321, 246.97, NOW),
]


@pytest.fixture(params=["memory", "local"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> RunStore:
    return InMemoryRunStore() if request.param == "memory" else LocalRunStore(tmp_path / "paper")


def test_an_empty_store_has_nothing(store: RunStore) -> None:
    assert store.load_plan(TUE) is None
    assert store.load_batches() == []
    assert store.load_expected() is None
    assert store.load_fills() == {}


def test_records_round_trip_exactly(store: RunStore) -> None:
    store.save_plan(PLAN)
    store.save_batch(BATCH)
    store.save_expected(EXPECTED)
    assert store.load_plan(TUE) == PLAN
    assert store.load_plan(MON) is None
    assert store.load_batches() == [BATCH]
    assert store.load_expected() == EXPECTED


def test_fills_round_trip_by_trade_date_oldest_first(store: RunStore) -> None:
    store.save_fills(TUE, FILLS)
    store.save_fills(MON, FILLS[:1])
    store.save_fills(MON, [])  # a save replaces: MON's orders filled nothing after all
    assert store.load_fills() == {MON: [], TUE: FILLS}
    assert list(store.load_fills()) == [MON, TUE]


def test_batches_come_back_oldest_first_and_a_save_replaces(store: RunStore) -> None:
    later = OrderBatch(dt.date(2026, 12, 14), BATCH.orders[:1])
    store.save_batch(later)
    store.save_batch(OrderBatch(TUE, BATCH.orders[:1]))
    store.save_batch(BATCH)  # replaces the first save for TUE
    assert store.load_batches() == [BATCH, later]


def test_local_writes_leave_no_temporary_files(tmp_path: Path) -> None:
    store = LocalRunStore(tmp_path)
    store.save_plan(PLAN)
    store.save_batch(BATCH)
    store.save_expected(EXPECTED)
    store.save_expected(EXPECTED)
    store.save_fills(TUE, FILLS)
    files = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    assert files == [
        "expected.json",
        "fills/2026-12-08.json",
        "orders/2026-12-08.json",
        "plans/2026-12-08.json",
    ]


def _corrupt(path: Path, edit: Callable[[dict[str, object]], object]) -> None:
    raw = json.loads(path.read_text())
    path.write_text(json.dumps(edit(raw)))


@pytest.mark.parametrize(
    ("save", "path", "load", "edit"),
    [
        ("plan", "plans/2026-12-08.json", "plan", lambda r: {**r, "trade_date": "tomorrow"}),
        (
            "plan",
            "plans/2026-12-08.json",
            "plan",
            lambda r: {k: v for k, v in r.items() if k != "targets"},
        ),
        (
            "batch",
            "orders/2026-12-08.json",
            "batches",
            lambda r: {**r, "orders": [{"symbol": "X"}]},
        ),
        (
            "batch",
            "orders/2026-12-08.json",
            "batches",
            lambda r: {**r, "orders": [{**r["orders"][0], "side": "short"}]},
        ),  # type: ignore[index]
        ("expected", "expected.json", "expected", lambda r: {**r, "positions": [1, 2]}),
        ("expected", "expected.json", "expected", lambda r: [r]),
        ("fills", "fills/2026-12-08.json", "fills", lambda r: {**r, "fills": [{"qty": 1}]}),
        (
            "fills",
            "fills/2026-12-08.json",
            "fills",
            lambda r: {**r, "fills": [{**r["fills"][0], "qty": -1}]},  # type: ignore[index]
        ),
    ],
)
def test_a_malformed_record_is_a_store_error(
    tmp_path: Path,
    save: str,
    path: str,
    load: str,
    edit: Callable[[dict[str, object]], object],
) -> None:
    store = LocalRunStore(tmp_path)
    {
        "plan": lambda: store.save_plan(PLAN),
        "batch": lambda: store.save_batch(BATCH),
        "expected": lambda: store.save_expected(EXPECTED),
        "fills": lambda: store.save_fills(TUE, FILLS),
    }[save]()
    _corrupt(tmp_path / path, edit)
    loader = {
        "plan": lambda: store.load_plan(TUE),
        "batches": store.load_batches,
        "expected": store.load_expected,
        "fills": store.load_fills,
    }[load]
    with pytest.raises(StoreError, match="malformed"):
        loader()


def test_invalid_json_is_a_store_error(tmp_path: Path) -> None:
    store = LocalRunStore(tmp_path)
    store.save_expected(EXPECTED)
    (tmp_path / "expected.json").write_text("{not json")
    with pytest.raises(StoreError, match="cannot read"):
        store.load_expected()

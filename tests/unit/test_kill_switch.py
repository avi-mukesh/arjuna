"""The kill switch fails closed (CLAUDE.md safety rule 5, ADR 0015)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from arjuna.risk.kill_switch import (
    FileKillSwitchStore,
    InMemoryKillSwitchStore,
    KillSwitch,
    KillSwitchState,
)
from tests.unit.broker_helpers import BrokenStore

NOW = dt.datetime(2026, 12, 5, 21, 30, tzinfo=dt.UTC)
SRC = Path(__file__).resolve().parents[2] / "src"


def test_a_switch_that_was_never_set_counts_as_engaged() -> None:
    assert KillSwitch(InMemoryKillSwitchStore()).is_engaged()


def test_engage_and_disengage() -> None:
    switch = KillSwitch(InMemoryKillSwitchStore())
    switch.disengage("checked by Avi")
    assert not switch.is_engaged()
    switch.engage("reconciliation failed")
    assert switch.is_engaged()


def test_a_store_that_cannot_be_read_counts_as_engaged() -> None:
    assert KillSwitch(BrokenStore()).is_engaged()


@pytest.mark.parametrize("engaged", [0, "", None, "false"])
def test_only_an_explicit_false_lets_orders_through(engaged: object) -> None:
    state = KillSwitchState(engaged=engaged, reason="bad store", changed_at=NOW)  # type: ignore[arg-type]
    assert KillSwitch(InMemoryKillSwitchStore(state)).is_engaged()


def test_disengaging_needs_a_reason() -> None:
    switch = KillSwitch(InMemoryKillSwitchStore())
    with pytest.raises(ValueError, match="say why"):
        switch.disengage("   ")
    assert switch.is_engaged()


@pytest.mark.parametrize("reason", ["", "   "])
def test_engaging_never_fails_for_want_of_a_reason(reason: str) -> None:
    store = InMemoryKillSwitchStore()
    switch = KillSwitch(store)
    switch.disengage("ready")
    switch.engage(reason)
    assert switch.is_engaged()
    assert store.state is not None
    assert store.state.reason == "engaged with no reason given"


def test_the_file_store_round_trips_and_writes_atomically(tmp_path: Path) -> None:
    path = tmp_path / "state" / "kill_switch.json"
    switch = KillSwitch(FileKillSwitchStore(path))
    assert switch.is_engaged()  # no file yet
    switch.disengage("ready for paper")
    assert not switch.is_engaged()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["engaged"] is False
    assert saved["reason"] == "ready for paper"
    assert dt.datetime.fromisoformat(saved["changed_at"]).tzinfo is not None
    assert list(path.parent.iterdir()) == [path]  # the temp file was renamed into place
    switch.engage("stop")
    assert KillSwitch(FileKillSwitchStore(path)).is_engaged()


def test_the_file_store_does_not_depend_on_a_fixed_temp_name(tmp_path: Path) -> None:
    """Two writers must not share a temp file: here a stale one is even a directory."""
    path = tmp_path / "kill_switch.json"
    (tmp_path / "kill_switch.json.tmp").mkdir()
    switch = KillSwitch(FileKillSwitchStore(path))
    switch.disengage("ready")
    switch.engage("stop")
    assert switch.is_engaged()
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "kill_switch.json",
        "kill_switch.json.tmp",
    ]


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not json",
        "[]",
        '{"engaged": "false", "reason": "x", "changed_at": "2026-12-05T21:30:00+00:00"}',
        '{"engaged": 0, "reason": "x", "changed_at": "2026-12-05T21:30:00+00:00"}',
        '{"engaged": false, "reason": "x"}',
        '{"engaged": false, "reason": "x", "changed_at": "yesterday"}',
        '{"engaged": false, "reason": "x", "changed_at": "2026-12-05T21:30:00+00:00", "y": 1}',
    ],
)
def test_a_damaged_file_counts_as_engaged(tmp_path: Path, content: str) -> None:
    path = tmp_path / "kill_switch.json"
    path.write_text(content, encoding="utf-8")
    assert KillSwitch(FileKillSwitchStore(path)).is_engaged()


def test_only_broker_submit_calls_send() -> None:
    """Every order path goes through Broker.submit, which checks the switch first."""
    calls = {
        p.relative_to(SRC).as_posix(): p.read_text().count("._send(") for p in SRC.rglob("*.py")
    }
    assert {f: n for f, n in calls.items() if n} == {"arjuna/execution/broker.py": 1}

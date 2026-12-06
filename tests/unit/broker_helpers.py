"""Kill switches and account snapshots for broker tests."""

from __future__ import annotations

from arjuna.execution.broker import AccountSnapshot, Position
from arjuna.risk.kill_switch import InMemoryKillSwitchStore, KillSwitch, KillSwitchState


class BrokenStore:
    """A store that can't be reached (a file system or DynamoDB error)."""

    def read(self) -> KillSwitchState | None:
        raise OSError("store unreachable")

    def write(self, state: KillSwitchState) -> None:
        raise OSError("store unreachable")


def open_switch() -> KillSwitch:
    """A kill switch explicitly disengaged, so orders may go out."""
    switch = KillSwitch(InMemoryKillSwitchStore())
    switch.disengage("tests")
    return switch


def account(cash: float, holdings: dict[str, tuple[float, float]] | None = None) -> AccountSnapshot:
    """An account snapshot from cash and {symbol: (shares, price)}."""
    positions = tuple(Position(s, q, p) for s, (q, p) in sorted((holdings or {}).items()))
    return AccountSnapshot(cash=cash, positions=positions)

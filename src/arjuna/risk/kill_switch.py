"""The kill switch: one flag that stops every order (CLAUDE.md safety rule 5, ADR 0015).

**Fail closed.** ``is_engaged()`` returns False only when the store positively says the switch
was disengaged. A switch that was never set, a store that can't be read, a record in the wrong
shape, or any error at all counts as *engaged*, so no order goes out.

The flag lives in a ``KillSwitchStore``: a JSON file locally, DynamoDB on AWS (Phase 5), and
in memory in tests.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import structlog

log = structlog.get_logger(__name__)

DEFAULT_KILL_SWITCH_PATH = Path("data/kill_switch.json")


class KillSwitchEngagedError(RuntimeError):
    """Raised instead of sending an order while the kill switch is engaged."""


@dataclass(frozen=True)
class KillSwitchState:
    engaged: bool
    reason: str
    """Why it was last changed, e.g. 'reconciliation failed' or 'checked by Avi'."""
    changed_at: dt.datetime
    """When it was last changed (UTC)."""


class KillSwitchStore(Protocol):
    def read(self) -> KillSwitchState | None:
        """The stored state, or None if it was never set. Raise if it can't be read."""
        ...

    def write(self, state: KillSwitchState) -> None: ...


class InMemoryKillSwitchStore:
    """For tests. Starts unset (so engaged, like every store) unless given a state."""

    def __init__(self, state: KillSwitchState | None = None) -> None:
        self.state = state

    def read(self) -> KillSwitchState | None:
        return self.state

    def write(self, state: KillSwitchState) -> None:
        self.state = state


class FileKillSwitchStore:
    """A JSON file: ``{"engaged": bool, "reason": str, "changed_at": ISO-8601 UTC}``."""

    def __init__(self, path: Path = DEFAULT_KILL_SWITCH_PATH) -> None:
        self.path = path

    def read(self) -> KillSwitchState | None:
        if not self.path.exists():
            return None
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or set(raw) != {"engaged", "reason", "changed_at"}:
            raise ValueError(f"{self.path}: expected keys engaged, reason, changed_at")
        engaged, reason, changed_at = raw["engaged"], raw["reason"], raw["changed_at"]
        if not isinstance(engaged, bool) or not isinstance(reason, str):
            raise ValueError(f"{self.path}: engaged must be true/false and reason a string")
        if not isinstance(changed_at, str):
            raise ValueError(f"{self.path}: changed_at must be an ISO-8601 string")
        return KillSwitchState(engaged, reason, dt.datetime.fromisoformat(changed_at))

    def write(self, state: KillSwitchState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "engaged": state.engaged,
            "reason": state.reason,
            "changed_at": state.changed_at.isoformat(),
        }
        # A temp file of its own (two writers must not share one), then an atomic rename: a
        # reader sees the old file or the new one, never half of either.
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(payload, indent=2) + "\n")
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class KillSwitch:
    def __init__(self, store: KillSwitchStore) -> None:
        self._store = store

    def is_engaged(self) -> bool:
        """True unless the store positively says disengaged (fail closed). Never raises."""
        try:
            state = self._store.read()
        except Exception as exc:  # anything at all: treat as engaged
            log.error("kill_switch_check_failed", error=repr(exc))
            return True
        if state is None:
            log.warning("kill_switch_never_set", hint="disengage it explicitly to allow orders")
            return True
        return state.engaged is not False  # only an explicit False lets orders through

    def engage(self, reason: str = "") -> None:
        """Stop all orders. Never refused for want of a reason: stopping must always work."""
        self._set(True, reason.strip() or "engaged with no reason given")

    def disengage(self, reason: str) -> None:
        """Allow orders again. Needs a reason: this is the step that lets money move."""
        if not reason.strip():
            raise ValueError("say why the kill switch is being disengaged")
        self._set(False, reason.strip())

    def _set(self, engaged: bool, reason: str) -> None:
        self._store.write(KillSwitchState(engaged, reason, _utc_now()))
        log.warning("kill_switch_changed", engaged=engaged, reason=reason)

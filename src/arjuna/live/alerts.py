"""Alerts to a human. For now they are log lines; Phase 5 sends them by email (SNS)."""

from __future__ import annotations

from typing import Protocol

import structlog

log = structlog.get_logger(__name__)


class Alerter(Protocol):
    def alert(self, subject: str, body: str) -> None: ...


class LogAlerter:
    """Writes each alert as a warning log line (with the run_id, like every line)."""

    def alert(self, subject: str, body: str) -> None:
        log.warning("alert", subject=subject, body=body)

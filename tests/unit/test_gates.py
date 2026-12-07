"""The three gates in front of real money (CLAUDE.md rule 1)."""

from __future__ import annotations

from typing import Any

import pytest

from arjuna.config.schema import EnvironmentConfig
from arjuna.live.gates import LiveGateError, check_gates

RISK = {
    "max_order_notional": 1000,
    "max_daily_turnover": 0.5,
    "initial_deployment_max_turnover": 1.0,
    "max_gross_leverage": 1.0,
    "reconcile_tolerance": 0.01,
}


def env(name: str, *, enabled: bool = False) -> EnvironmentConfig:
    broker = {"paper": "alpaca_paper", "live": "alpaca_live", "backtest": "sim"}[name]
    raw: dict[str, Any] = {"env": name, "broker": broker, "live": {"enabled": enabled}}
    return EnvironmentConfig.model_validate({**raw, "risk": RISK})


def test_live_with_all_three_gates_open_runs() -> None:
    check_gates(env("live", enabled=True), confirm_live=True, environ={"ARJUNA_ENV": "live"})


@pytest.mark.parametrize(
    ("enabled", "confirm", "environ", "missing"),
    [
        (True, True, {}, ["ARJUNA_ENV=live"]),
        (True, False, {"ARJUNA_ENV": "live"}, ["--confirm-live"]),
        (False, True, {"ARJUNA_ENV": "live"}, ["live.enabled: true"]),
        (False, False, {}, ["ARJUNA_ENV=live", "--confirm-live", "live.enabled: true"]),
    ],
)
def test_live_with_any_gate_closed_is_refused(
    enabled: bool, confirm: bool, environ: dict[str, str], missing: list[str]
) -> None:
    with pytest.raises(LiveGateError) as refused:
        check_gates(env("live", enabled=enabled), confirm_live=confirm, environ=environ)
    for gate in missing:
        assert gate in str(refused.value)


def test_paper_needs_no_gate() -> None:
    check_gates(env("paper"), confirm_live=False, environ={})
    check_gates(env("paper"), confirm_live=False, environ={"ARJUNA_ENV": "paper"})


def test_a_shell_set_up_for_one_env_cannot_drive_another() -> None:
    with pytest.raises(LiveGateError, match="ARJUNA_ENV='live' but --env is 'paper'"):
        check_gates(env("paper"), confirm_live=False, environ={"ARJUNA_ENV": "live"})
    with pytest.raises(LiveGateError, match="ARJUNA_ENV='paper' but --env is 'live'"):
        check_gates(env("live", enabled=True), confirm_live=True, environ={"ARJUNA_ENV": "paper"})


def test_confirm_live_outside_live_is_refused() -> None:
    """A flag meant for real money on a paper run is a sign of confusion: stop."""
    with pytest.raises(LiveGateError, match="only for --env live"):
        check_gates(env("paper"), confirm_live=True, environ={})

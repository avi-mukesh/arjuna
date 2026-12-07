"""The three gates in front of real money (CLAUDE.md rule 1).

Anything run against ``--env live`` needs all of:

1. the environment variable ``ARJUNA_ENV=live``,
2. the ``--confirm-live`` flag on the command line,
3. ``live.enabled: true`` in ``configs/environments/live.yaml``.

Only Avi sets these; code never does. A missing gate refuses the run, dry runs included (a
dry run still reads the live account). ``ARJUNA_ENV`` naming a different environment from
``--env`` is refused too, so a shell left set up for one account can't drive another.
"""

from __future__ import annotations

from collections.abc import Mapping

from arjuna.config.schema import EnvironmentConfig, EnvName

ENV_VAR = "ARJUNA_ENV"


class LiveGateError(RuntimeError):
    """A gate is closed: nothing runs."""


def check_gates(env: EnvironmentConfig, *, confirm_live: bool, environ: Mapping[str, str]) -> None:
    declared = environ.get(ENV_VAR)
    if declared is not None and declared != env.env.value:
        raise LiveGateError(f"{ENV_VAR}={declared!r} but --env is {env.env.value!r}")
    if env.env is not EnvName.LIVE:
        if confirm_live:
            raise LiveGateError("--confirm-live is only for --env live")
        return
    missing = []
    if declared != EnvName.LIVE.value:
        missing.append(f"{ENV_VAR}=live")
    if not confirm_live:
        missing.append("--confirm-live")
    if not env.live.enabled:
        missing.append("live.enabled: true in configs/environments/live.yaml")
    if missing:
        raise LiveGateError("live trading needs all three gates; missing: " + ", ".join(missing))

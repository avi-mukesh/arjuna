"""Unit tests never see real broker keys or the machine's ARJUNA_ENV (CLAUDE.md rule 4).

`uv run --env-file .env pytest` would otherwise hand them the real Alpaca paper keys, and a
test that reached the real broker would read (or trade) the paper account. Tests that need a
key set it themselves with monkeypatch.
"""

from __future__ import annotations

import pytest

from arjuna.execution.alpaca import KEY_ENV, SECRET_ENV
from arjuna.live.gates import ENV_VAR

SCRUBBED = (KEY_ENV, SECRET_ENV, "ALPACA_LIVE_API_KEY", "ALPACA_LIVE_SECRET_KEY", ENV_VAR)


@pytest.fixture(autouse=True)
def _no_real_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in SCRUBBED:
        monkeypatch.delenv(name, raising=False)

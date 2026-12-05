"""Append-only trial ledger."""

from __future__ import annotations

from pathlib import Path

import pytest

from arjuna.research.trial_ledger import Trial, append_trial, distinct_configs, read_trials


def trial(config_hash: str, sharpe: float) -> Trial:
    return Trial(
        timestamp=Trial.now(),
        run_id="r",
        kind="backtest",
        config_name="x",
        config_hash=config_hash,
        start="2008-01-02",
        end="2026-11-20",
        n_obs=4753,
        sharpe=sharpe,
        skew=-0.1,
        excess_kurtosis=3.0,
    )


def test_appends_and_counts_distinct_configs(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "ledger.jsonl"
    assert read_trials(path) == []
    assert distinct_configs(path) == 0
    append_trial(path, trial("aaa", 0.7))
    append_trial(path, trial("aaa", 0.7))  # the same config rerun is not a new trial
    append_trial(path, trial("bbb", 0.9))
    got = read_trials(path)
    assert [t.config_hash for t in got] == ["aaa", "aaa", "bbb"]
    assert got[2].sharpe == 0.9
    assert distinct_configs(path) == 2
    assert len(path.read_text().splitlines()) == 3  # one JSON object per line


def test_nan_metrics_are_stored_as_strict_json(tmp_path: Path) -> None:
    import json
    import math

    path = tmp_path / "ledger.jsonl"
    append_trial(path, trial("aaa", math.nan))  # e.g. a run that never left cash
    record = json.loads(path.read_text(), parse_constant=lambda c: pytest.fail(f"bare {c}"))
    assert record["sharpe"] is None
    assert math.isnan(read_trials(path)[0].sharpe)

"""Append-only trial ledger (CLAUDE.md conventions, PLAN.md section 3).

Every backtest, sweep point and walk-forward run appends one line of JSON. The deflated Sharpe
ratio (Phase 3) reads N, the number of distinct configurations tried, from here: every variant
you look at counts, including the ones you threw away. Never edit or delete lines.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from arjuna.backtest.metrics import summarize

DEFAULT_LEDGER = Path("data/trial_ledger.jsonl")
_FLOAT_FIELDS = ("sharpe", "skew", "excess_kurtosis")


@dataclass(frozen=True)
class Trial:
    timestamp: str
    """UTC, ISO 8601."""
    run_id: str
    kind: str
    """"backtest", later "sweep" and "walkforward"."""
    config_name: str
    config_hash: str
    start: str
    end: str
    n_obs: int
    sharpe: float
    skew: float
    excess_kurtosis: float

    @staticmethod
    def now() -> str:
        return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def append_trial(path: Path, trial: Trial) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        record = {
            k: None if isinstance(v, float) and math.isnan(v) else v
            for k, v in asdict(trial).items()
        }
        fh.write(json.dumps(record, allow_nan=False) + "\n")


def read_trials(path: Path) -> list[Trial]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return [_from_record(json.loads(line)) for line in fh if line.strip()]


def _from_record(record: dict[str, Any]) -> Trial:
    """NaN metrics are stored as null (strict JSON) and come back as NaN."""
    for key in _FLOAT_FIELDS:
        if record.get(key) is None:
            record[key] = math.nan
    return Trial(**record)


def distinct_configs(path: Path) -> int:
    """N for the deflated Sharpe ratio: rerunning the same config is not a new trial."""
    return len({t.config_hash for t in read_trials(path)})


def record_run(
    path: Path, *, kind: str, run_id: str, config_name: str, config_hash: str, returns: pd.Series
) -> Trial:
    """Summarise a run's daily net returns and append it to the ledger."""
    s = summarize(returns)
    trial = Trial(
        timestamp=Trial.now(),
        run_id=run_id,
        kind=kind,
        config_name=config_name,
        config_hash=config_hash,
        start=str(returns.index[0].date()),
        end=str(returns.index[-1].date()),
        n_obs=s.n_obs,
        sharpe=s.sharpe,
        skew=s.skew,
        excess_kurtosis=s.excess_kurtosis,
    )
    append_trial(path, trial)
    return trial

"""A small strategy config over the synthetic AAA/BBB/CCC test panel."""

from __future__ import annotations

from typing import Any

from arjuna.config.schema import StrategyConfig


def make_config(**overrides: Any) -> StrategyConfig:
    raw: dict[str, Any] = {
        "name": "test_trend",
        "strategy": "trend_following",
        "universe": {
            "name": "test",
            "currency": "USD",
            "assets": [
                {"symbol": s, "name": s, "asset_class": "equity"} for s in ("AAA", "BBB", "CCC")
            ],
        },
        "backtest": {"start": "2022-01-03"},
    }
    for section, values in overrides.items():
        raw[section] = values
    return StrategyConfig.model_validate(raw)

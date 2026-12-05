"""Strategy lookup by the ``strategy:`` key in a strategy config."""

from __future__ import annotations

from arjuna.strategies.base import Strategy
from arjuna.strategies.trend_following import TrendFollowing

STRATEGIES: dict[str, Strategy] = {s.name: s for s in (TrendFollowing(),)}


def get_strategy(name: str) -> Strategy:
    try:
        return STRATEGIES[name]
    except KeyError:
        raise KeyError(f"unknown strategy {name!r}; known: {sorted(STRATEGIES)}") from None

"""Trading-cost assumptions (PLAN.md section 1 Costs, ADR 0003).

Every trade pays, as a fraction of the traded notional:

    (half_spread_bps + slippage_bps + extra_slippage_bps) / 10_000 + commission_per_share / price

half_spread: crossing half the bid-ask spread. slippage: the price moving while the order fills.
extra_slippage: live fills come a few minutes after the official open the backtest uses.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from arjuna.config.schema import UniverseConfig

BPS = 1e-4


@dataclass(frozen=True)
class CostModel:
    """Per-symbol cost parameters, aligned to a panel's columns."""

    rate: pd.Series
    """Proportional cost per unit of notional traded (spread + slippage + extra), as a fraction."""
    commission_per_share: pd.Series
    """Currency per share traded."""

    def __post_init__(self) -> None:
        # rates_at works positionally, so both Series must list the symbols in the same order.
        if not self.rate.index.equals(self.commission_per_share.index):
            raise ValueError("rate and commission_per_share must have the same symbols, in order")

    @classmethod
    def from_universe(cls, universe: UniverseConfig, extra_slippage_bps: float) -> CostModel:
        if extra_slippage_bps < 0:
            raise ValueError(f"extra_slippage_bps must be >= 0, got {extra_slippage_bps}")
        symbols = list(universe.symbols)
        rate = pd.Series(
            [
                (a.costs.half_spread_bps + a.costs.slippage_bps + extra_slippage_bps) * BPS
                for a in universe.assets
            ],
            index=symbols,
        )
        commission = pd.Series(
            [a.costs.commission_per_share for a in universe.assets], index=symbols
        )
        return cls(rate=rate, commission_per_share=commission)

    @classmethod
    def free(cls, symbols: list[str]) -> CostModel:
        """No costs at all: for the 'gross' run that the cost drag is measured against."""
        zero = pd.Series(0.0, index=symbols)
        return cls(rate=zero, commission_per_share=zero.copy())

    def rates_at(self, prices: np.ndarray) -> np.ndarray:
        """Total cost as a fraction of notional for each symbol, trading at ``prices``.

        Where a price is NaN (not listed) the rate is NaN; the engine never trades there.
        """
        with np.errstate(invalid="ignore", divide="ignore"):
            per_share = np.where(
                self.commission_per_share.to_numpy() > 0,
                self.commission_per_share.to_numpy() / prices,
                0.0,
            )
        return self.rate.to_numpy() + per_share

# EWMA volatility

**Code:** `src/arjuna/signals/volatility.py` · **Tests:** `tests/unit/test_volatility.py`, `tests/test_no_lookahead.py`

## Intuition
Volatility, the typical size of daily moves, changes over time and clusters: calm weeks
follow calm weeks, wild weeks follow wild weeks. So the best guess for *tomorrow's* vol leans on
*recent* days. EWMA (exponentially weighted moving average) gives each past squared return a
weight that fades smoothly with age, instead of the all-or-nothing weights of a rolling window.

A rolling 60-day window counts a crash day fully for 60 days, then drops it on day 61: the
estimate falls off a cliff for no market reason, and position sizes ($\sigma_{\text{target}} / \sigma$)
jump that day. EWMA has no cliff.

## Formula
With daily simple returns $r_t$ and half-life $h$ (default 60 sessions), the decay factor is

```math
\lambda = 2^{-1/h},
```

the daily variance is updated each session by

```math
\sigma_t^2 = (1 - \lambda)\, r_t^2 + \lambda\, \sigma_{t-1}^2,
```

and the annualised vol is

```math
\sigma_t^{\text{ann}} = \sqrt{252\, \sigma_t^2}.
```

A squared return $h$ sessions old has half today's weight; $2h$ old, a quarter. Equivalent $\lambda$
for $h = 60$ is $\approx 0.9885$ (RiskMetrics' classic daily $\lambda = 0.94$ is a half-life of
≈ 11 days: much faster).

Implementation details:
- **Zero mean:** we average $r_t^2$, not $(r_t - \bar{r})^2$. Daily mean returns (~0.03%) are tiny next to daily
  moves (~1%), and estimating the mean adds noise.
- **Normalised weights early on** (`adjust=True`): the first estimates divide by the sum of the
  weights used so far instead of pretending there's infinite history.
- **Warm-up:** no estimate until an asset has `min_periods` returns (default $h$, rounded up).
- **Gaps** (missing data, pre-inception) are skipped, not treated as 0% days.
- A **floor** (`vol.min_vol`, default 5%) is applied before sizing so near-zero vol can't produce huge weights.

## Real data (2010–2019 medians)
SPY 13.8%, TLT 13.3%, IEF 5.7%, GLD 15.1%, UUP 7.3%. SPY: 11.9% on 14 Feb 2020 → 38.6% on
16 Mar 2020 → still 29.7% in September 2020. With $h = 60$ the estimate fades slowly, so positions
stay small for months after a shock.

## Assumptions
- Recent volatility predicts near-future volatility (vol clustering). It does, well, at
  horizons of days to weeks.
- Returns are roughly symmetric with mean ≈ 0 over the window.
- One half-life suits every asset class.

## How it breaks
- **Regime jumps:** vol can jump overnight (e.g. Covid, the Swiss franc de-peg). EWMA lags by
  roughly a half-life, so positions are too big right at the start of a crisis.
- **Too slow on the way down:** after a spike, a 60-day half-life keeps positions small long
  after markets calm, which can miss the recovery.
- **Choice of $h$ is a trade-off:** short $h$ reacts fast but is noisy (more turnover); long $h$ is
  smooth but slow. Tune it in Phase 3 sweeps, looking for a plateau, not a peak.
- **Close-to-close only:** vol from daily closes includes overnight gaps but misses swings
  within the day that reverse by the close.

## Reference
J.P. Morgan/Reuters (1996), *RiskMetrics — Technical Document*, 4th ed., Ch. 5 (exponentially
weighted volatility estimates).

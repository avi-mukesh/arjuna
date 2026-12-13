# Volatility targeting

**Code:** `src/arjuna/portfolio/sizing.py`, `constraints.py`, `correlation.py` · **Tests:**
`tests/unit/test_sizing.py`, `test_constraints.py`, `test_correlation.py`, `tests/test_no_lookahead.py`

## Intuition
A signal says *which way*; sizing says *how much*. Holding equal **money** in each ETF lets the
wild ones dominate: £1 in commodities (vol ~25%) swings five times as much as £1 in a
short-term bond fund (~5%). Vol targeting holds equal **risk** instead: each position is sized
so it would swing about the same amount, and the whole book is scaled to a chosen annual vol
(10%). As vol rises in a crisis, positions shrink automatically; as markets calm, they grow.

## Formula
At each session $t$, with $s_i$ the signal, $\sigma_i$ the floored annualised EWMA vol, $N_t$ the
number of assets that have a signal at $t$, and $\sigma_{\text{target}}$ the target vol
(`sizing.target_vol`):

**1. Equal risk per asset.**

```math
w_i = s_i \cdot \frac{\sigma_{\text{target}} / \sqrt{N_t}}{\sigma_i}
```

Each full-signal position then has vol $w_i \sigma_i = \sigma_{\text{target}} / \sqrt{N_t}$.

**2. Portfolio overlay.** With $x_i = w_i \sigma_i$ and $\rho$ the EWMA correlation matrix,
multiply every weight by

```math
k = \min\left(\frac{\sigma_{\text{target}}}{\sigma_p},\ 2\right), \qquad \sigma_p = \sqrt{x^\top \rho\, x}
```

Down without limit, up at most 2× (`sizing.max_overlay_scale`).

**3. Constraints.** Long-only (applied to the signal *before* step 2, so the overlay measures
the positions actually held), cap each $\lvert w_i \rvert$ at 0.25, then if
$\sum_i \lvert w_i \rvert \gt 1.0$ scale the whole row down proportionally.

**Why $\sqrt{N}$, worked:** 12 positions at 2.9% vol each. With $N$ positions of equal risk $a$
and the same pairwise correlation $\rho$,

```math
\sigma_p = a \sqrt{N + N(N-1)\rho}
```

| $\rho$ | $\sigma_p$ |
|---|---|
| 0 | 2.9% × $\sqrt{12}$ = 10% ($\sqrt{N}$ is exactly right) |
| 0.3 | ≈ 21% |
| 1 | 12 × 2.9% ≈ 35% (vols add) |

The $N(N-1) = 132$ pairs swamp the 12 own variances, so even mild correlation matters. Step 1
fixes *relative* sizes; step 2 fixes the *level* using the real correlations.

**Worked example** (target 10%, $N = 4$, uncorrelated): IEF ($s = 1$, $\sigma$ = 5%) → 1.0;
TLT ($s = 1$, $\sigma$ = 10%) → 0.5; SPY ($s = -1$) → 0 (long-only); DBC ($s = 0.5$, $\sigma$ = 25%)
→ 0.1. Risk 5% + 5% + 2.5%, so $\sigma_p = \sqrt{25 + 25 + 6.25} = 7.5$% and the overlay
multiplies by $k = 4/3$. Caps: IEF 1.33 → 0.25, TLT 0.67 → 0.25, DBC 0.13 stays.
Gross 0.63, so no leverage scaling. (This is `test_size_positions_long_only_overlay_then_caps`.)

**Covariance $\Sigma = D \rho D$:** correlations come from a zero-mean EWMA (same half-life as
vol); the vols on the diagonal of $D$ are the *floored* ones (PLAN.md §1, one $\sigma$
everywhere). With unfloored vols this equals the EWMA covariance exactly (tested: $w^\top \Sigma w$
equals the EWMA of the squared portfolio return).
Each pair is estimated on the days both assets traded, so around listing dates a day's matrix
could be internally inconsistent (not positive semi-definite, e.g. $\rho_{AB} = \rho_{BC} = 0.9$
but $\rho_{AC} = -0.9$). Such a day is repaired by clipping negative eigenvalues; on the real data
no day needs it (smallest eigenvalue 0.005).

**Why cap the scale-up at 2×:** with one asset held, an uncapped overlay sizes it to
$\sigma_{\text{target}} / \sigma$ whatever its signal, so +0.05 and +1 become the same position
(154 days since 2008). Capping $k$ keeps a weak signal small. Scaling *down* is never capped: too much risk is
always cut.

**Why the gross cap scales proportionally:** the largest weights are the *quietest* assets.
Trimming only those would cut bond risk and tilt the book towards equities and commodities.
The per-asset cap does trim the biggest on purpose: it's a guard against trusting one very low
vol estimate.

## Real data (Tiingo, 12 ETFs, 2008 onwards, sign signal)
- Overlay factor $k$ (before the 2× cap): median 1.03, 5–95% range 0.59–3.37. It would scale
  *up* on 52% of days, mostly when few assets are held; the 2× cap binds on 15%.
- The limits bind more often than not: an asset hits the 0.25 cap on 79% of days (the quiet
  ones: TIP, IEF, UUP), and the 1.0 gross cap binds on 55%.
- So the final ex-ante vol is usually *below* target: median 7.7%, 5–95% range 3.9–10%. With no
  leverage and a 0.25 cap, a low-vol book can't reach 10%.
- Oct 2008: IEF 0.25, TLT 0.19, UUP 0.25 (vol 5.9%). Mar 2020: bonds, gold, dollar (8.6%).
  Jun 2022 ($k$ would be 3.2, capped at 2): DBC 0.11, UUP 0.25, the rest cash (3.3%).
  17 Jun 2008: DBC alone, 0.23.

## Assumptions
- Recent vol and correlation (60-day half-life) predict the next week's. True on average
  (vol clusters), false at the moment of a shock.
- Returns are roughly normal, so vol describes risk. Fat tails mean a "10% vol" book can still
  lose much more than 10% in a bad month.
- Correlations are stable enough to estimate from ~60 days of data. They are noisy, and they
  jump towards 1 in crises.

## How it breaks
- **Vol spikes after the loss:** the EWMA reacts to a crash *after* the first big down days, so
  positions are cut after the damage (Mar 2020).
- **Low vol → big positions → bigger shock:** quiet markets invite large positions just before a
  regime change (the 2022 bond sell-off from very low rate vol). The vol floor and the 0.25 cap
  exist for this.
- **Correlation breakdown:** a diversified-looking book becomes one bet when correlations jump;
  the overlay only notices after ~a half-life.
- **Scale-up concentration:** when few assets have positive signals, the overlay scales them up
  towards the target. The 2× scale cap and the 0.25 asset cap bound it, but it is still a
  concentrated bet.
- **Turnover:** vol and correlation move daily, so weights drift even with unchanged signals.
  The no-trade band (slice 3) absorbs this.

## Reference
Moreira & Muir (2017), "Volatility-Managed Portfolios", *Journal of Finance* 72(4), 1611–1644.
For trend following specifically: Hurst, Ooi & Pedersen (2017), "A Century of Evidence on
Trend-Following Investing", *Journal of Portfolio Management* 44(1).

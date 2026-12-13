# The deflated Sharpe ratio: how sure are we, after all the searching?

**Code:** `src/arjuna/research/deflated_sharpe.py`, shown by `arjuna backtest` · **Tests:**
`tests/unit/test_deflated_sharpe.py` · **Decision record:** ADR 0012

## Intuition
A measured Sharpe ratio can be high for two kinds of luck, and the deflated Sharpe ratio (DSR)
handles both:

1. **Noise in one backtest.** Even with no searching, a 19-year Sharpe has a standard error of
   about 0.23. More data shrinks it; negative skew and fat tails widen it, because a sample
   may not yet contain its fair share of rare big losses. (Strategy B, earning +1% a month with
   a 1% monthly chance of −30%: over 5 years there's a 55% chance ($0.99^{60} \approx 0.55$) the
   backtest never sees a crash.)
2. **Selection.** Picking the best of $N$ configs picks the luckiest. How much luck that adds
   depends on how *different* the configs' results are. If they're near-copies (neighbouring
   settings with almost the same returns), searching adds almost nothing.

The **probabilistic Sharpe ratio (PSR)** handles (1): the probability that the true Sharpe
beats a benchmark. The **DSR** is the PSR with the benchmark raised to handle (2).

## Formulas (Sharpe per period, here daily = annual / $\sqrt{252}$)
The probabilistic Sharpe ratio of a measured Sharpe $\mathrm{SR}$ against a benchmark $\mathrm{SR}^\ast$ is

```math
\mathrm{PSR}(\mathrm{SR}^\ast) = \Phi\left( \frac{(\mathrm{SR} - \mathrm{SR}^\ast)\sqrt{T - 1}}{\sqrt{1 - \gamma_3\,\mathrm{SR} + \dfrac{\gamma_4 - 1}{4}\,\mathrm{SR}^2}} \right)
```

- $\Phi$: standard normal CDF; $T$: number of daily returns; $\gamma_3$: skew; $\gamma_4$: kurtosis
  (3 = normal).
- Negative $\gamma_3$ or $\gamma_4 \gt 3$ make the denominator bigger, so the probability smaller.

The benchmark the DSR raises it to, the Sharpe expected from luck alone, is

```math
\mathrm{SR}^\ast = s \left[ (1 - \gamma)\, \Phi^{-1}\!\left(1 - \frac{1}{N}\right) + \gamma\, \Phi^{-1}\!\left(1 - \frac{1}{N e}\right) \right]
```

- $N$: distinct configs in the trial ledger; $s$: standard deviation of their Sharpes;
  $\gamma \approx 0.5772$ (Euler–Mascheroni, `EULER_GAMMA` in the code), $e \approx 2.718$.
- The bracket ≈ the expected largest of $N$ standard normal draws: 1.9 for $N = 20$, 2.5 for
  $N = 100$ (checked by Monte Carlo in the tests).

Then

```math
\mathrm{DSR} = \mathrm{PSR}(\mathrm{SR}^\ast).
```

## Real data (2008 to 2026, `arjuna backtest` after the sweeps and walk-forwards)

| | Value |
|---|---|
| Sharpe (annual) | 0.76 over 4,753 sessions |
| Skew, excess kurtosis | −0.55, 3.2 |
| Trials in the ledger | $N = 28$, Sharpe spread $s = 0.037$ |
| Luck bar $\mathrm{SR}^\ast$ | **0.08** |
| $P(\text{true Sharpe} \gt 0)$, no selection | 99.9% |
| **DSR: $P(\text{true Sharpe} \gt \mathrm{SR}^\ast)$** | **99.8%** |

What-ifs, same returns, different search histories:

| Search history | $\mathrm{SR}^\ast$ | DSR |
|---|---|---|
| Our ledger: 28 near-copies, $s = 0.037$ | 0.08 | 99.8% |
| 28 genuinely different ideas, $s = 0.20$ | 0.41 | 93.2% |
| 1,000 different ideas, $s = 0.20$ | 0.65 | 67.6% |

- **The edge over zero is very likely real.** Our searching barely moved the bar (0.08), because
  it only explored a plateau.
- **That's a weaker claim than it sounds.** It says "better than doing nothing", not "better than
  60/40". With 60/40's 0.73 as the benchmark, the PSR is only **55%**: a coin flip. The case for
  the strategy is its diversification (low correlation, shallow drawdowns), not a higher Sharpe.
- **Skew and kurtosis hardly matter here.** With a *daily* Sharpe of 0.048, the term under the
  denominator's square root is $1 + 0.55 \times 0.048 + \tfrac{5.2}{4} \times 0.048^2 \approx 1.03$.
  They bite with monthly data or very high Sharpes.
- **Keep the search narrow.** Trying 1,000 different ideas would drop the same 0.76 to a 68%
  DSR. Every new idea costs evidence; the ledger keeps count.

## Assumptions
- Trials' Sharpes are roughly normally distributed around the true Sharpe of zero under the
  null, and $s$, the spread *across trials*, stands in for how much selection can add.
- $N$ counts distinct config hashes, including each walk-forward procedure. Near-copies inflate
  $N$, but they also shrink $s$, which dominates: $\mathrm{SR}^\ast$ grows only like $\sqrt{2 \ln N}$.
- The formula for the PSR's standard error is asymptotic (large $T$), fine for 4,753 days.

## How it breaks
- **Trials outside the ledger don't count.** Ideas tried in a notebook, or results you
  remember from elsewhere, deflate nothing. That's why CLAUDE.md says never to bypass the ledger.
- **A ledger mixing unrelated strategies** inflates $s$ and over-deflates. If a second strategy
  arrives, filter trials by strategy family.
- **One bad regime can still dominate.** A high DSR over 2008 to 2026 says nothing about a
  future unlike those years.

## References
Bailey, D. H. and López de Prado, M. (2014), "The Deflated Sharpe Ratio: Correcting for
Selection Bias, Backtest Overfitting, and Non-Normality", *Journal of Portfolio Management*
40(5), 94–107.

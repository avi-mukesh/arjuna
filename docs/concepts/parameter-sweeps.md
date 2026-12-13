# Parameter sweeps: plateaus, peaks and the cost of looking

**Code:** `src/arjuna/research/sweep.py`, `arjuna sweep` · **Tests:** `tests/unit/test_sweep.py`
· **Decision record:** ADR 0010

## Intuition
A sweep reruns the backtest over a grid of settings to see how much the result depends on them.
It answers two questions:

1. **Is the result robust?** If nearby settings do about as well (a *plateau*), the exact choice
   doesn't matter much and the edge isn't hiding in one lucky number. A lone high cell among
   worse neighbours (a *peak*) is most likely noise that happened to fit history.
2. **What do the settings trade off?** For example, a wider no-trade band trades less (lower
   costs) but tracks the target less closely.

A sweep does **not** tell you the best setting's Sharpe is real. Picking the best of many noisy
results biases it upward, and the more you try the bigger the bias. That's why every grid point
goes in the trial ledger, and why Phase 3 adds walk-forward and the deflated Sharpe ratio.

## Formulas
- **Grid:** every combination of the listed values (one parameter → a row; two → a heatmap).
- **Neighbourhood Sharpe** of a cell = mean Sharpe of the cell and every cell next to it
  (a 3×3 box in 2-D, three cells in 1-D, clipped at the edges). Worked, with the Q2 sweeps:

  | band | 0.01 | 0.02 | 0.03 | 0.04 | 0.05 |
  |---|---|---|---|---|---|
  | A Sharpe | 0.70 | 0.72 | **0.74** | 0.73 | 0.72 |
  | B Sharpe | 0.55 | 0.58 | **0.95** | 0.57 | 0.54 |

  At 0.03: A's neighbourhood is $(0.72 + 0.74 + 0.73)/3$ = **0.73**, close to its own 0.74.
  B's is $(0.58 + 0.95 + 0.57)/3$ = **0.70**, far below its own 0.95. The gap is the warning.
- **Selection bias:** if a strategy has no edge and each backtest's Sharpe is noise with standard
  error $\sigma \approx 0.23$ (19 years), the best of $N$ *independent* tries is typically
  $z_N \sigma$ above zero, where $z_N = \mathbb{E}\left[\max(Z_1, \dots, Z_N)\right]$ is the
  expected largest of $N$ standard normal draws: $z_{20} \approx 1.9$ → 0.44,
  $z_{200} \approx 2.7$ → 0.63, $z_{1000} \approx 3.2$ → 0.74. For large $N$, $z_N$ grows like
  $\sqrt{2 \ln N}$: slowly, but without limit.

## Real data: band × vol half-life (2008 to 2026, 25 backtests, net of costs)

| band \ half-life | 20 | 40 | 60 | 90 | 120 |
|---|---|---|---|---|---|
| 0.01 | 0.78 | 0.77 | 0.76 | 0.74 | 0.74 |
| 0.02 | 0.78 | 0.79 | **0.76** | 0.73 | 0.74 |
| 0.03 | 0.79 | 0.78 | 0.76 | 0.74 | 0.74 |
| 0.05 | 0.77 | 0.71 | 0.71 | 0.69 | 0.70 |
| 0.08 | 0.67 | 0.74 | 0.73 | 0.68 | 0.75 |

(**bold** = the base config.)
- **A broad plateau.** Every cell is between 0.67 and 0.79, a spread well inside one standard
  error (≈ 0.23). Neither parameter matters much, which is good: the result isn't hiding in a
  lucky setting. It also means "the best cell" (0.79) is not worth switching to: +0.03 is noise.
- **Faster vol (half-life 20) is a touch better** along the top rows, consistently rather than
  in one cell, but by less than the noise.
- **The band barely moves turnover:** 0.01 → 0.08 only cuts it from 15× to 9× NAV a year, and
  the half-life hardly matters (14.7× to 15.3×). So most trades are *bigger than 0.08*: the
  targets themselves jump. The likely cause is the `sign` signal, which moves in steps of 0.25
  whenever one of its four lookbacks flips. That points at `signal.signal_type` next, not the band.
- These 25 points raised the ledger's $N$ from 1 to 25. Because they are highly correlated
  (neighbouring settings give nearly the same returns), the *effective* number of independent
  trials is much smaller. The deflated Sharpe ratio has to account for both.

### Follow-up: `sign` vs `scaled` signal (2 backtests)

| | Net Sharpe | Gross Sharpe | CAGR | Max DD | Turnover | Cost drag | Weekly target move (median) |
|---|---|---|---|---|---|---|---|
| sign | 0.76 | 0.84 | 5.3% | −11.8% | 13.9× | 0.65% | 0.26 |
| scaled | 0.67 | 0.73 | 4.4% | −10.1% | 9.9× | 0.46% | 0.19 |

- `scaled` does cut turnover by about 30% and saves 0.19%/yr in costs, confirming the `sign`
  signal's steps cause part of it.
- But its *gross* Sharpe is lower too (0.84 → 0.73): on this history the signal itself is weaker,
  and that loss is bigger than the cost saving. So it's not a cost fix.
- Even `scaled` moves the targets a median 0.19 a week. The rest comes from the overlay rescaling
  every weight as vol and correlation estimates change, and from weekly rebalancing.
- Conclusion for now: keep `sign`. The 0.65%/yr cost drag is the price of a signal that works
  better gross. Turnover stays a Phase 7 question (real fills) rather than something to tune away.

## Assumptions
- Values are listed in a meaningful order, so "next to" means "a similar setting".
- Grid points share one price panel and one cost model; only the strategy config changes.
- Sharpe is the judge. Two configs with equal Sharpe can still differ in drawdown or turnover,
  so the table shows those too.

## How it breaks
- **Sweeping until something works:** each sweep adds trials. A plateau found after trying 50
  different parameter pairs is itself a selected result.
- **Coarse grids hide peaks and plateaus alike:** with only three values a "plateau" may just be
  three samples of a bumpy surface.
- **In-sample only:** every cell is judged on the same history it would be chosen on. Walk-forward
  tests the choice on data it hasn't seen.

## Reference
Bailey, D. H., Borwein, J., López de Prado, M. and Zhu, Q. J. (2014), "Pseudo-Mathematics and
Financial Charlatanism: The Effects of Backtest Overfitting on Out-of-Sample Performance",
*Notices of the AMS* 61(5), 458–471.

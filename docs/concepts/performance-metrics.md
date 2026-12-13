# Performance metrics: Sharpe, Sortino, drawdown, and what they miss

**Code:** `src/arjuna/backtest/metrics.py`, `report.py`, `benchmarks.py` · **Tests:**
`tests/unit/test_metrics.py`, `test_report.py` · **Decision record:** ADR 0009

## Intuition
Return alone says nothing about how bumpy the ride was or how bad it got. The metrics answer
three questions: how much did it earn per unit of risk (Sharpe, Sortino)? How much could you have
lost from a high (max drawdown)? And how does it behave when everything else falls (crisis
periods, correlation to SPY)?

## Formulas (daily simple returns $r_1, \dots, r_n$, 252 sessions a year, risk-free rate 0)

```math
\begin{aligned}
\text{CAGR} &= \left( \prod_{t=1}^{n} (1 + r_t) \right)^{252/n} - 1
\\ \text{Volatility} &= \operatorname{std}(r)\,\sqrt{252}
\\ \text{Sharpe} &= \frac{\operatorname{mean}(r)}{\operatorname{std}(r)}\,\sqrt{252}
\\ \text{Sortino} &= \frac{\operatorname{mean}(r)}{\sqrt{\operatorname{mean}\left(\min(r, 0)^2\right)}}\,\sqrt{252}
\\ \text{Drawdown}_t &= \frac{\text{NAV}_t}{\max_{\tau \le t} \text{NAV}_\tau} - 1
\\ \text{Calmar} &= \frac{\text{CAGR}}{\lvert \text{max drawdown} \rvert}
\\ \text{Cost drag} &= \text{CAGR}_{\text{gross}} - \text{CAGR}_{\text{net}}
\end{aligned}
```

- **CAGR** is the steady annual rate that gives the same end value.
- **Sharpe:** means add over a year (×252) and, for independent days, variances add (×252), so
  std scales by $\sqrt{252}$. Example: mean 0.04%, std 1% → 0.63.
- **Sortino:** only down days count as risk.
- **Max drawdown** is the worst drawdown. Worked: 100 → 120 → 90 → 110 → 80 → 130 gives
  $(80 - 120)/120$ = **−33.3%**. The 110 never regained 120, so it's one drawdown, underwater
  for 3 sessions.
- **Turnover** = $\sum \lvert \text{trades} \rvert$ per year, buys and sells both counted, in
  multiples of NAV.
- **Cost drag:** gross is the same strategy run with zero costs.

**Leverage doesn't change Sharpe.** At 2× size every daily move doubles, so mean and std both
double. That's why Sharpe is the fair comparison across strategies with different risk.

## Real data (2008-01-02 to 2026-11-20; `arjuna backtest`, trial #1 in the ledger)

| | Strategy | SPY | 60/40 | Equal wt |
|---|---|---|---|---|
| CAGR | 5.3% | 10.5% | 7.8% | 6.3% |
| Vol | 7.1% | 19.7% | 11.1% | 11.2% |
| Sharpe | 0.76 | 0.61 | 0.73 | 0.60 |
| Max drawdown | −11.8% | −52.4% | −31.8% | −33.9% |
| Correlation to SPY | 0.26 | – | 0.97 | 0.91 |
| 2008 | +8.7% | −37.0% | −18.1% | −19.5% |
| 2022 | −1.7% | −18.2% | −16.6% | −13.9% |

- Sharpe is only a little ahead of 60/40, but the drawdown is a third as deep, and correlation to
  SPY is low. Its value is in the *mix*: it earns when the usual portfolio doesn't.
- Cost drag is 0.65%/yr from 13.9× turnover, which takes the Sharpe from 0.84 (gross) to 0.76.
- Skew is **negative**: daily −0.55, monthly −0.19, quarterly −0.42 (SPY: monthly −0.55,
  quarterly −0.80). Textbook trend following has positive skew, partly from *shorting* into
  crashes; long-only, the best we can do in a crash is go to cash. Vol targeting also cuts
  positions after a spike, which trims the big up-months.
- Rolling 1-year Sharpe: median 0.80, below zero 13% of the time. The worst spell was
  Apr 2015 to Jan 2016, −11.8%, recovered in Jul 2017.

## Assumptions
- Risk-free rate 0, matching the engine's 0% cash. A T-bill rate would lower every Sharpe,
  the strategy's least (it's mostly invested, and SPY is always fully invested).
- $\sqrt{252}$ scaling assumes independent days. Trends are mildly autocorrelated, so annualised
  vol is slightly understated.
- Benchmarks run through the same engine with the same costs, so comparisons are like for like.

## How it breaks
- **Sharpe hides tails:** two strategies with equal Sharpe can be "lose small, win big" or
  "win small, lose big". Check skew, Sortino and drawdown, and remember that a crash which
  hasn't happened yet isn't in any of them.
- **Sharpe is noisy:** over 19 years its standard error is roughly $\sqrt{1/19} \approx 0.23$, so
  0.76 vs 0.73 is no evidence at all.
- **Selection inflates it:** the best of $N$ tried configs has an upward-biased Sharpe. The trial
  ledger records every run so the deflated Sharpe ratio (Phase 3) can correct for $N$.

## Reference
Sharpe, W. F. (1994), "The Sharpe Ratio", *Journal of Portfolio Management* 21(1), 49–58.

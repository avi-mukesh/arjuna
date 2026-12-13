# Time-series momentum

**Code:** `src/arjuna/signals/momentum.py` · **Tests:** `tests/unit/test_momentum.py`, `tests/test_no_lookahead.py`

## Intuition
"Time-series" momentum compares an asset only with its own past: has it gone up or down over
the last $L$ days? If up, expect a little more up; if down, a little more down. (This differs from
*cross-sectional* momentum, which ranks assets against each other.) Trends persist because
information spreads slowly, investors under-react and then pile in, and big players
like central banks and hedgers move gradually.

One lookback is a fragile bet on one speed of trend. Averaging 1, 3, 6 and 12 months
(21/63/126/252 trading days) gives a signal that is stronger when the speeds agree and weaker
when they don't.

## Formula
With $r_{t-L,t}$ the total return from the close $L$ sessions before $t$ to the close of $t$
(dividends included, compounded from daily returns) and $\sigma_t$ the annualised EWMA vol known
at $t$, floored at `vol.min_vol` (the same $\sigma$ sizing uses; PLAN.md §1), the **sign** signal is

```math
s_L = \operatorname{sign}\left(r_{t-L,t}\right) \in \{-1, 0, +1\}
```

and the **scaled** signal is

```math
s_L = \frac{1}{2}\operatorname{clip}\left(\frac{r_{t-L,t}}{\sigma_t \sqrt{L/252}},\ -2,\ 2\right) \in [-1, 1].
```

The signal is the average of $s_L$ over the set of lookbacks $\mathcal{L}$, in $[-1, 1]$:

```math
s = \frac{1}{\lvert \mathcal{L} \rvert} \sum_{L \in \mathcal{L}} s_L, \qquad \mathcal{L} = \{21, 63, 126, 252\}.
```

**Sign signal values.** With four lookbacks the sum of four values of $\pm 1$ is $-4$, $-2$, $0$,
$2$ or $4$, so the signal is one of **−1, −0.5, 0, +0.5, +1**. A return of exactly 0% gives sign 0 and could add
$\pm 0.25$ or $\pm 0.75$, but that essentially never happens with real prices.
- +1: up over all four horizons. +0.5: three up, one down (e.g. a long uptrend with a recent
  pullback). 0: split 2–2, no clear trend.
- Long-only (`allow_short: false`): any signal $s \le 0$ becomes weight 0, meaning hold none. That is
  "sell" only if we currently hold it. We never go short.

**Scaled signal.** $\sigma \sqrt{L/252}$ is the typical size of an $L$-day move (vol grows with
$\sqrt{\text{time}}$ when daily returns are independent), so the ratio is "how many standard
deviations was this move?". Example, +5% over 63 days:
- IEF, $\sigma$ = 6%: typical 63-day move = 6% × $\sqrt{63/252}$ = 3%, so $5/3 = 1.67$ sd, giving
  $s = 0.83$.
- GLD, $\sigma$ = 15%: typical move = 7.5%, so 0.67 sd, giving $s = 0.33$.

The same 5% is a strong trend for a quiet bond fund and noise for gold. The clip at $\pm 2$ sd stops
one crash or melt-up from dominating; halving puts each lookback in $[-1, 1]$.

**Insufficient history:** NaN (so weight 0) unless every lookback has $L$ returns and $\sigma$ is known.
Never average over only the lookbacks that happen to be available (PLAN.md §1).

## Real data (Tiingo, 12 ETFs)
- Oct 2008: SPY −1, TLT +0.5. Mar 2020: SPY −1, TLT +1, GLD +0.5. In both crashes the signal
  moved out of equities and into bonds/gold, the "crisis alpha" trend following is known for.
- Jun 2022: SPY −1 *and* TLT −1, because stocks and bonds fell together. With long-only and
  both negative, the strategy sits mostly in cash.
- Jun 2009: SPY 0 (horizons split 2–2) just as the recovery got going. The signal is slow
  at turning points by design.
- From 2008, sign values across all ETFs: −1 11.7%, −0.5 14.4%, 0 17.3%, +0.5 22.0%, +1 34.7%.
  Share of days with a positive signal: SPY 72%, QQQ 74%, TLT 45%, DBC 43%.
- UUP's first signal is 29 Feb 2008, 252 sessions after its first return.
- Sign and scaled signals correlate at 0.90. They mostly agree, and scaled is graded.

## Assumptions
- Returns are positively autocorrelated over 1–12 months, i.e. trends persist. This is the bet.
- Past trends in these asset classes continue to persist out of sample.
- For `scaled`: vol scales with $\sqrt{\text{time}}$, which assumes independent daily returns. That's slightly at
  odds with the trend assumption, but a fine approximation for normalising.

## How it breaks
- **Turning points:** V-shaped reversals (Mar–Apr 2009, Apr 2020) hurt. The signal is still
  short or flat when the market rips back, and the 12-month lookback takes months to flip.
- **Choppy, trendless markets:** the signal flips back and forth, paying costs each time
  (whipsaw). The no-trade band and weekly rebalancing reduce this.
- **Crowding:** many trend followers on the same signals can exit together and amplify moves.
- **Long-only removes half the edge:** in a bear market the best a long-only trend follower can
  do is be flat, not profit from the fall.
- **Overfitting the lookbacks:** tuning $L$ to the backtest is easy and dangerous. Phase 3 sweeps
  and the deflated Sharpe ratio exist to catch this.

## Reference
Moskowitz, Ooi & Pedersen (2012), "Time Series Momentum", *Journal of Financial Economics*
104(2), 228–250.

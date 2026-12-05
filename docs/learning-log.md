# Learning log

Avi's running notes and answers to the Socratic questions asked while building Arjuna.
Newest entries at the top.

---

## 2026-11-22: Phase 1 warm-up (trading calendar, dividend adjustment)

**Q1. Why isn't a Mon–Fri calendar (`pd.bdate_range`) good enough for "last 63 trading days"
and "last trading day of the week"?**

*Avi:* Counting 63 Mon–Fri days could give only 62 real trading days if one was a holiday,
and the backtest would see the same bar for the holiday and the day before.

*Feedback:* Right on both counts. The second point is the dangerous one. Reindexing onto
Mon–Fri and forward-filling gives the holiday a copy of the previous bar, i.e. a fake
**0% return day**. That biases vol estimates down (extra zeros) and makes EWMA decay count
days when nothing traded. It also breaks "last trading day of the week": in a Good Friday
week, the Mon–Fri calendar says rebalance on Friday, a day with no data, so the rebalance is
silently skipped or mislabelled. The backtest won't notice. Nothing crashes, the numbers are
just slightly wrong. Hence `data/calendar.py` built on the real NYSE calendar.

**Q2. Are vendor "adjusted" prices (past prices rewritten using later dividends) look-ahead bias?**

*Avi:* That sounds like look-ahead bias.

*Feedback:* A good instinct, but mostly **no, for returns**. Ratio back-adjustment multiplies
every price before an ex-dividend date by the same factor (1 − D/P). A return is a ratio of two
prices, so the factor cancels for any window that doesn't straddle the ex-date. A window that
does straddle it gets the *total* return (price change + dividend), which an investor at *t*
really earned and could compute from information known at *t*. So return-based signals and vol
from adjusted data don't leak the future.

Where it **does** go wrong:
- **Price levels.** Adjusted past prices are not prices anyone traded at. Share counts, lot
  rounding, min-notional rules or "price > $X" filters on adjusted levels use numbers that
  only exist with hindsight.
- **Stale caches.** Every new dividend rewrites the whole adjusted history, so a cached
  adjusted series silently disagrees with a fresh download.
- **Additive adjustment** (subtracting the dividend instead of scaling) does distort returns.

Design consequence for Phase 1: cache **raw** bars plus corporate actions, derive total returns
for signals/vol ourselves, and use raw prices for anything involving shares or dollars.

## 2026-11-24: Phase 1 cache (overlap re-fetch)

**Q1. In the simulation, why does the update after 28 Jun 2024 request from 14 Jun, not 1 Jul?**

*Avi:* We re-fetch the last 10 trading days counting from and including Fri 28 Jun. Juneteenth
(19 Jun) is a holiday, so counting back lands on 14 Jun.

*Feedback:* Exactly right. The overlap is positional on cached rows
(`existing.index[len - 10]`), so it's in trading days automatically. Its purpose is to replace
rows the vendor corrected after we cached them, e.g. a late dividend.

**Q2. What's the risk of making the overlap much bigger, e.g. 252 days?**

*Avi:* It would be expensive.

*Feedback:* Mostly not, actually. It's still **one request per symbol**; the response is just
252 rows instead of 10. The real costs are elsewhere:
- **Reproducibility.** The wider the window, the more past rows can silently change between runs.
  Re-running a backtest with the *same config hash* could give a different Sharpe than the one
  in the trial ledger, because the data underneath changed. (Lesson for Phase 3: record a data
  snapshot ID or hash with each trial, not just the config hash.)
- **Noise.** More rows compared means more `cached_rows_revised` warnings for trivial vendor
  float tweaks. Warnings that fire all the time get ignored.
- **It's a trade-off, not a fix.** Any window misses corrections older than itself; the backstop
  for those is an occasional `--refresh`.
So the overlap size trades catching late corrections against keeping history stable. 10 days
covers the usual case (dividends posted a day or two late).

## 2026-11-26: Phase 2 warm-up (EWMA vol, execution timing)

**Q1. What happens to a rolling 60-day vol estimate on day 61 after a −12% crash day, and
why does it matter when weights are target_vol / σ?**

*Avi:* On day 61 the −12% drop leaves the window, so vol is suddenly smaller and a higher
weight is assigned even though the market may still be uncertain.

*Feedback:* Correct. The estimate falls off a cliff on a date set by window arithmetic, not by
the market, so positions jump and trading spikes that day. EWMA fades the crash day smoothly
(half weight after one half-life, a quarter after two).

**Q2. Weights are decided at the close of t and traded at the open of t+1. What does a
backtest assume if it applies the new weights to the close-to-close return?**

*Avi (after a worked example):* Old weight 50%, new weight 100%, close(t) $100, open(t+1) $98,
close(t+1) $99. Naive backtest: 100% × (99/100 − 1) = **−1%**. Reality: start with $100, $50
invested; overnight it drops to $49 (−2%), NAV $99; rebalance to 100% at the open; then
×99/98, NAV = 99 × 99/98 = $100.0102, i.e. **+0.01%**.

*Feedback:* Exactly right, including rebalancing the NAV you actually have at the open. The
naive version uses the close both to decide and to trade, which is look-ahead. Overnight returns
belong to the *old* weights (dividends too, since whoever held at the previous close receives
them); intraday returns belong to the new weights. The engine models each day as those two legs,
with costs charged on the open-price trade.

**Decision:** assets without enough history for every lookback get no signal (weight 0) until
they do (option (a); recorded in PLAN.md §1).

## 2026-11-29: Time-series momentum

**Q1. With `signal_type: sign` and four lookbacks, what values can the signal take? Long-only,
what does −0.5 turn into? What does +0.5 say?**

*Avi:* −1, 0 or 1. −0.5 means sell. +0.5 means the ETF has recently been trending up.

*Feedback:* Partly right. Each lookback gives ±1, but the signal is their *average*: a sum of
four ±1s is −4, −2, 0, 2 or 4, so the signal is one of **−1, −0.5, 0, +0.5, +1**. Long-only means
any signal ≤ 0 gives weight 0: hold none. That is "sell" only if we currently hold some, and
never a short. +0.5 means 3 of 4 horizons are up and one is down, e.g. up over 3/6/12 months but
down over the last month: an uptrend with a recent pullback, so a weaker signal than +1.

**Q2. Why does `scaled` divide by σ·√(L/252)?**

*Avi:* Dividing by vol adjusts for risk. σ is annualised, so √(L/252) converts it to the
period L.

*Feedback:* Correct. σ·√(L/252) is the typical size of an L-day move, so the ratio counts
standard deviations. +5% over 63 days is 1.67 sd for IEF (σ 6%) but 0.67 sd for GLD (σ 15%).
√time scaling assumes independent daily returns.

## 2026-11-30: Data gaps

**Decision:** halt and alert on a data gap (ADR 0005). Code review found that one missing bar
made the 252-day lookback NaN for 252 sessions, forcing the asset to weight 0 for about a year,
and in live trading would have sold the position after a vendor glitch. Spanning the gap with
endpoint prices was rejected because a dividend on the missing day would be silently lost.

**Decision (2026-11-30):** the scaled signal uses the *floored* vol, the same σ as sizing. The
per-asset cap of 0.25 absorbs most of the difference; it only bites for moderate trends in TIP,
IEF and UUP when their vol is below 5%. Not added as a sweep parameter, since every extra trial
counts against the deflated Sharpe ratio.

## 2026-12-01: Volatility targeting

**Q1. Each of 12 ETFs is sized to contribute 2.9% vol (10% / √12). What is portfolio vol if
they are (a) uncorrelated, (b) perfectly correlated? Which does dividing by √N assume?**

*Avi:* (a) Variances add: √(12 × 2.9²) ≈ 10%. (b) With K_P = 0.5·K₁ + 0.5·K₂ and ρ = 1 the
portfolio vol is still 2.9%. (c) √N assumes no correlation; the real portfolio is riskier because
assets tend to be positively correlated.

*Feedback:* (a) and (c) right. (b) mixed two setups: the 2.9% already includes the weight
(w·σ = 2.9%), so positions *add* (K_P = X₁ + X₂), not average. With ρ = 1 vols add: 12 × 2.9% ≈
35%. In general vol_P = 2.9% · √(N + N(N−1)ρ): 10% at ρ = 0, ≈ 21% at ρ = 0.3. On (c): stock/bond
correlation was negative for most of 2000–2021, but correlations jump towards 1 in crises, and a
long-only book has nothing to offset them. Hence the portfolio overlay: √N sets the *relative*
sizes, the covariance overlay sets the *level*.

**Q2. Weights sum to 1.6, the cap is 1.0. Scale all down equally, or trim the biggest?**

*Avi:* Scale all by the same factor, to keep equal risk per ETF. Trimming only the largest (e.g.
one 0.25 weight among 99 of 0.01) would leave that asset contributing very different risk.

*Feedback:* Correct. In vol-targeted sizing the biggest weights are the *quietest* assets (bonds),
so trimming only them would tilt risk towards equities and commodities. The per-asset cap (0.25)
*does* trim the biggest on purpose: it's a concentration guard against trusting one very low vol
estimate, accepted at the cost of slightly unequal risk.

**Decision (2026-12-03):** the portfolio overlay scales weights both *up* and down, so the
portfolio aims for the same risk every day, within the 0.25-per-asset and 1.0-gross caps. The
alternative, scaling only down, would bet less when few trends are on. Example: 30 Jun 2022,
only DBC and UUP long, forecast vol 3.1%, k = 3.18. Up and down gives DBC 0.177, UUP 0.25 (vol
4.8%). Down-only gives DBC 0.056, UUP 0.25 (vol 2.3%). Accepted cost: in such periods most of
the risk sits in the few assets still trending, here mainly DBC.

**Decision (2026-12-03, from code review):** the overlay's scale-*up* is capped at 2×
(`sizing.max_overlay_scale`); scaling down stays unlimited. Uncapped, a lone held asset is sized
to target_vol / σ whatever its signal, so a +0.05 and a +1 signal gave the same position (154
days since 2008). With the cap, 30 Jun 2022 becomes DBC 0.111 (not 0.177), UUP 0.25. ADR 0006
records the whole sizing pipeline.

## 2026-12-05: Backtest engine (drift, no-trade band)

**Q1. Rebalance to SPY 0.50 / cash 0.50; SPY is +10% a week later. (a) SPY's weight? (b) The
trade back to 0.50? (c) What does an engine that assumes weights sit at target every day get
wrong?**

*Avi:* (a) 0.55 / 1.05 = 0.524. (b) Sell 0.024 of SPY. (c) Not sure.

*Feedback:* (a) and (b) right. (c) Assuming weights stay at target means silently rebalancing
*every day, for free*:
- **Costs:** the drift-correcting trades never happen, so their costs are never charged. Worse,
  the band compares the target with the *target* instead of the drifted holding, so the 0.024
  sell in (b) is missed entirely.
- **Returns:** a daily-rebalanced book trims winners every day. If SPY rises 1.92% a day for
  five days (+10% in total), holding 0.50 without trading makes +5.00%, but resetting to 0.50
  daily makes (1 + 0.5 × 1.92%)⁵ − 1 = +4.90%. In trends drift helps; in choppy markets it
  hurts. Either way the lazy engine is backtesting a different strategy from the one we trade.

**Q2. Band 0.02. (a) IEF target 0.24 → 0.25 → 0.24 → 0.25, starting at 0.24: trades with and
without the band? (b) Hold 0.015 of DBC, target becomes 0: what happens?**

*Avi:* (a) None with the band, three without. (b) The band stops us selling. Fix: check the band
first, then floor the signal to 0.

*Feedback:* (a) right: each move is 0.01, inside the band. (b) Right diagnosis; the fix needs
rewording. The target is *already* 0 (long-only floors the signal before sizing), so flooring
again changes nothing. The fix is an exception to the band: **a target of exactly 0 always
trades** (a full exit), however small the holding. Without it, a sold-out trend can leave
up to 0.02 of NAV per asset stranded indefinitely.

**Decision:** the engine trades an asset when |target − holding| > band, *or* when the target
is 0 and the holding isn't (full exit).

## 2026-12-05: Performance metrics (Sharpe, drawdown, Sortino)

**Q1. Strategy 5.3% return / 7.1% vol, SPY 10.6% / 19.7%. (a) Better return per unit risk?
(b) Run the strategy at 2× (borrowing at 0%): return, vol, Sharpe? (c) Why √252 for Sharpe but
252 for returns?**

*Avi:* (a) 0.75 vs 0.54: the strategy. (b) Return doubles, vol stays the same, Sharpe doubles.
(c) Variances add, standard deviations don't.

*Feedback:* (a) and (c) right: over a year means add (×252) and, for independent days,
variances add (×252), so the std scales by √252 and Sharpe = √252·μ/σ. (b) Vol doubles too:
every daily move is twice as big. 2× gives ~10.6% return at 14.2% vol, so Sharpe is
**unchanged**. That's why Sharpe is the fair comparison: leverage can't improve it. The 2× strategy
roughly matches SPY's return with three-quarters of its risk (ignoring borrowing costs and the
extra compounding drag at higher vol).

**Q2. (a) Max drawdown of 100 → 120 → 90 → 110 → 80 → 130, and time to recover? (b) Same mean and
std: A loses small and often, wins big rarely; B wins small and often, loses big rarely. Which,
and what tells them apart?**

*Avi:* (a) 30, three steps. (b) A; max drawdown, since B has big drawdowns.

*Feedback:* (a) The 110 never regains the 120 peak, so the drawdown runs from 120 to 80:
**−33.3%**, and NAV is underwater from step 1 to step 5 (4 steps). (b) Right, A. Max drawdown
separates them only if B's crash is in the sample; B can look perfect for years first. Sortino
(downside vol) and **skew** (A positive, B negative) also tell them apart, which is why the
deflated Sharpe ratio adjusts for skew and kurtosis.

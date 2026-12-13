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
every price before an ex-dividend date by the same factor $(1 - D/P)$. A return is a ratio of two
prices, so the factor cancels for any window that doesn't straddle the ex-date. A window that
does straddle it gets the *total* return (price change + dividend), which an investor at $t$
really earned and could compute from information known at $t$. So return-based signals and vol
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
why does it matter when weights are $\sigma_{\text{target}} / \sigma$?**

*Avi:* On day 61 the −12% drop leaves the window, so vol is suddenly smaller and a higher
weight is assigned even though the market may still be uncertain.

*Feedback:* Correct. The estimate falls off a cliff on a date set by window arithmetic, not by
the market, so positions jump and trading spikes that day. EWMA fades the crash day smoothly
(half weight after one half-life, a quarter after two).

**Q2. Weights are decided at the close of $t$ and traded at the open of $t+1$. What does a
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

*Feedback:* Partly right. Each lookback gives $\pm 1$, but the signal is their *average*: a sum
of four values of $\pm 1$ is $-4$, $-2$, $0$, $2$ or $4$, so the signal is one of
**−1, −0.5, 0, +0.5, +1**. Long-only means any signal $s \le 0$ gives weight 0: hold none. That is "sell" only if we currently hold some, and
never a short. +0.5 means 3 of 4 horizons are up and one is down, e.g. up over 3/6/12 months but
down over the last month: an uptrend with a recent pullback, so a weaker signal than +1.

**Q2. Why does `scaled` divide by $\sigma \sqrt{L/252}$?**

*Avi:* Dividing by vol adjusts for risk. $\sigma$ is annualised, so $\sqrt{L/252}$ converts it to
the period $L$.

*Feedback:* Correct. $\sigma \sqrt{L/252}$ is the typical size of an $L$-day move, so the ratio
counts standard deviations. +5% over 63 days is 1.67 sd for IEF ($\sigma$ 6%) but 0.67 sd for GLD
($\sigma$ 15%). $\sqrt{\text{time}}$ scaling assumes independent daily returns.

## 2026-11-30: Data gaps

**Decision:** halt and alert on a data gap (ADR 0005). Code review found that one missing bar
made the 252-day lookback NaN for 252 sessions, forcing the asset to weight 0 for about a year,
and in live trading would have sold the position after a vendor glitch. Spanning the gap with
endpoint prices was rejected because a dividend on the missing day would be silently lost.

**Decision (2026-11-30):** the scaled signal uses the *floored* vol, the same $\sigma$ as sizing. The
per-asset cap of 0.25 absorbs most of the difference; it only bites for moderate trends in TIP,
IEF and UUP when their vol is below 5%. Not added as a sweep parameter, since every extra trial
counts against the deflated Sharpe ratio.

## 2026-12-01: Volatility targeting

**Q1. Each of 12 ETFs is sized to contribute 2.9% vol (10% / $\sqrt{12}$). What is portfolio
vol if they are (a) uncorrelated, (b) perfectly correlated? Which does dividing by $\sqrt{N}$
assume?**

*Avi:* (a) Variances add: $\sqrt{12 \times 2.9^2} \approx 10$%. (b) With $K_P = 0.5 K_1 + 0.5 K_2$
and $\rho = 1$ the portfolio vol is still 2.9%. (c) $\sqrt{N}$ assumes no correlation; the real
portfolio is riskier because assets tend to be positively correlated.

*Feedback:* (a) and (c) right. (b) mixed two setups: the 2.9% already includes the weight
($w \sigma$ = 2.9%), so positions *add* ($K_P = X_1 + X_2$), not average. With $\rho = 1$ vols
add: 12 × 2.9% ≈ 35%. In general

```math
\sigma_P = 2.9\% \times \sqrt{N + N(N-1)\rho}
```

which is 10% at $\rho = 0$ and ≈ 21% at $\rho = 0.3$. On (c): stock/bond correlation was negative
for most of 2000–2021, but correlations jump towards 1 in crises, and a long-only book has
nothing to offset them. Hence the portfolio overlay: $\sqrt{N}$ sets the *relative* sizes, the
covariance overlay sets the *level*.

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
only DBC and UUP long, forecast vol 3.1%, $k = 3.18$. Up and down gives DBC 0.177, UUP 0.25 (vol
4.8%). Down-only gives DBC 0.056, UUP 0.25 (vol 2.3%). Accepted cost: in such periods most of
the risk sits in the few assets still trending, here mainly DBC.

**Decision (2026-12-03, from code review):** the overlay's scale-*up* is capped at 2×
(`sizing.max_overlay_scale`); scaling down stays unlimited. Uncapped, a lone held asset is sized
to $\sigma_{\text{target}} / \sigma$ whatever its signal, so a +0.05 and a +1 signal gave the same position (154
days since 2008). With the cap, 30 Jun 2022 becomes DBC 0.111 (not 0.177), UUP 0.25. ADR 0006
records the whole sizing pipeline.

## 2026-12-05: Backtest engine (drift, no-trade band)

**Q1. Rebalance to SPY 0.50 / cash 0.50; SPY is +10% a week later. (a) SPY's weight? (b) The
trade back to 0.50? (c) What does an engine that assumes weights sit at target every day get
wrong?**

*Avi:* (a) $0.55/1.05 = 0.524$. (b) Sell 0.024 of SPY. (c) Not sure.

*Feedback:* (a) and (b) right. (c) Assuming weights stay at target means silently rebalancing
*every day, for free*:
- **Costs:** the drift-correcting trades never happen, so their costs are never charged. Worse,
  the band compares the target with the *target* instead of the drifted holding, so the 0.024
  sell in (b) is missed entirely.
- **Returns:** a daily-rebalanced book trims winners every day. If SPY rises 1.92% a day for
  five days (+10% in total), holding 0.50 without trading makes +5.00%, but resetting to 0.50
  daily makes $(1 + 0.5 \times 0.0192)^5 - 1$ = +4.90%. In trends drift helps; in choppy markets it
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

**Decision:** the engine trades an asset when $\lvert \text{target} - \text{holding} \rvert \gt \text{band}$,
*or* when the target is 0 and the holding isn't (full exit).

## 2026-12-05: Performance metrics (Sharpe, drawdown, Sortino)

**Q1. Strategy 5.3% return / 7.1% vol, SPY 10.6% / 19.7%. (a) Better return per unit risk?
(b) Run the strategy at 2× (borrowing at 0%): return, vol, Sharpe? (c) Why $\sqrt{252}$ for
Sharpe but 252 for returns?**

*Avi:* (a) 0.75 vs 0.54: the strategy. (b) Return doubles, vol stays the same, Sharpe doubles.
(c) Variances add, standard deviations don't.

*Feedback:* (a) and (c) right: over a year means add (×252) and, for independent days,
variances add (×252), so the std scales by $\sqrt{252}$ and
$\text{Sharpe} = \sqrt{252} \cdot \mu / \sigma$. (b) Vol doubles too:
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

## 2026-12-05: Reading the Phase 2 results (noise, turnover, skew)

**Sharpe 0.76 vs 60/40's 0.73 is noise.** The standard error of an annual Sharpe over $T$ years
is about (Lo, 2002)

```math
\operatorname{SE}(\mathrm{SR}) \approx \sqrt{\frac{1 + \mathrm{SR}^2 / 2}{T}}
```

With $\mathrm{SR} = 0.76$ and $T = 18.9$ that's ≈ 0.26, so a rough 95% range is 0.24 to 1.28. A gap of 0.03 is far inside it. What *is* structural is the drawdown
(−11.8% vs −31.8%) and the low correlation to SPY (0.26).

**Turnover 13.9× NAV a year costs 0.65% a year.** Turnover is buys plus sells per year as a
multiple of NAV (net asset value): on $100,000 that's ≈ $1.39m traded, about 0.3 × NAV at each
of the ≈ 47 rebalances. The average cost is 0.65% / 13.9 ≈ 4.7 bps per dollar traded (1 bp =
0.01%). Cheap per trade, but costs eat ≈ 11% of the gross return (5.9% → 5.3% CAGR) and take
Sharpe from 0.84 to 0.76. The cause is that weekly targets move a median 0.26 of NAV. Phase 3
can test a wider band, a smoother signal or a slower overlay.

**Skew is negative (−0.55 daily) because we're long-only.** Skew measures lopsidedness: positive
means rare big gains (a lottery ticket), negative means rare big losses (selling insurance).
Classic trend followers have positive skew because they go *short* in a crash and make big
gains as it continues. Long-only, the best we can do is go to cash: the first leg of a crash
hits before the signal flips, and once we're in cash we earn 0% while the market keeps falling.
So the big upside tail is gone, though cash and bonds still made +8.7% in 2008. Vol targeting
also cuts size after volatile spells, which trims the big rebound days. Monthly skew (−0.19) is
still less negative than SPY's (−0.55).

## 2026-12-05: Overfitting and parameter sweeps

**Q1.** A strategy with no edge; each backtest's Sharpe is noise with standard error 0.23. (a)
What Sharpe would the best of 20 configs show? (b) What does that mean for our 0.76?

*Avi:* (a) $1.9 \times 0.23 \approx 0.44$. (b) 0.76 is significant: enough evidence that
Sharpe $\gt 0$.

*Feedback:* (a) Right. (b) Right, but only for $N = 1$: $0.76/0.23 \approx 3.3$ standard errors. But the bar
rises with the number of configs tried: best of 200 ≈ 0.63, best of 1,000 ≈ 0.74. Fat tails and
negative skew also widen the noise beyond 0.23. And beating 0 isn't the useful test; beating
60/40 (0.73) is, and 0.03 is noise.

**Q2.** Sweep A: 0.70 0.72 0.74 0.73 0.72 0.71. Sweep B: 0.55 0.58 0.95 0.57 0.54 0.52. Which do
you trust, and what is B's spike?

*Avi:* A, because it's robust across nearby band widths; B got lucky at 0.03. B's spike means
we've overfitted the parameter to history.

*Feedback:* Right. A plateau protects against a fragile parameter, but a whole plateau can still
be lucky; only out-of-sample tests and the deflated Sharpe ratio address that.

**First real sweep (band × vol half-life, 25 points):** a broad plateau, 0.67 to 0.79. The band
only cuts turnover from 15× to 9× NAV, so most trades are bigger than any band we'd use: the
targets themselves jump. Suspect the `sign` signal's 0.25 steps; test `signal_type` next.

**`sign` vs `scaled` (2 points, ledger $N$ now 26):** `scaled` cuts turnover from 13.9× to 9.9×
and cost drag from 0.65% to 0.46%, but its gross Sharpe falls from 0.84 to 0.73, so net Sharpe
falls from 0.76 to 0.67. The signal steps explain part of the turnover; the overlay and weekly
rebalancing explain the rest. Keep `sign`: cutting turnover here costs more than it saves.

## 2026-12-05: Walk-forward

**Q1.** Each year we pick the best (band, half-life) using only earlier years. (a) Why is the
stitched OOS Sharpe usually below the chosen configs' IS Sharpe? (b) Our sweep was a plateau:
predict OOS/IS.

*Avi:* (a) The parameters were chosen to fit the in-sample data. (b) Near 1, because the flat
plateau suggests the signal is robust.

*Feedback:* (a) Right: the winner's IS Sharpe includes the luck that made it win, and luck
doesn't repeat (the winner's curse). (b) Right, with a caveat: the ratio also falls if the
strategy simply does worse later, so compare with the un-tuned base config too.

**Q2.** Anchored vs rolling 5-year window. (a) Which reacts faster? (b) Standard error of a
5-year Sharpe?

*Avi:* (a) Rolling, since only recent years count. (b) $0.23 \times \sqrt{19/5} \approx 0.46$.

*Feedback:* Both right. So a 5-year window can't tell 0.76 from 0.79 (a 15th of a standard
error).

**Result (2013 to 2026 OOS):** anchored 0.79, rolling 0.80, never-tuned base 0.78; OOS/IS 0.98
and 1.00. Your prediction held. Rolling switched 5 times with IS Sharpes from 0.39 to 1.09,
the $\pm 0.46$ noise in action. Tuning adds nothing measurable: the defaults are fine.

## 2026-12-05: Deflated Sharpe ratio

**Q1.** Positive Sharpe, skew −0.55, kurtosis above 3. (a) Bigger or smaller PSR denominator?
(b) More or less sure? (c) Why do rare big losses make a Sharpe less trustworthy?

*Avi:* (a) Both make it bigger. (b) Less sure. (c) Not sure.

*Feedback:* (a), (b) right. (c) A sample may not yet contain its fair share of rare big losses:
strategy B (+1% a month, 1% monthly chance of −30%) has a 55% chance of a crash-free 5-year
backtest. With fat tails, one event in or out changes everything, so the estimate is noisier.

**Q2.** Our 28 trials are near-copies. (a) Does $N = 28$ over- or under-state the searching?

*Avi:* Overstates it: the real number of independent tries is nearer a handful.

*Feedback:* Right. The formula notices near-copies through $s$, the spread of Sharpe across
trials (0.037 for ours): searching can only add about $2 \times 0.037 \approx 0.07$ to the best
result. The separate question "is one backtest's 0.76 just noise?" is handled by $\sqrt{T - 1}$
in the PSR.

**Result:** $\mathrm{SR}^\ast = 0.08$, DSR = 99.8%. The edge over zero is very likely real, but against 60/40's
0.73 the PSR is only 55%: the case for the strategy is diversification, not a higher Sharpe.

## 2026-12-05: Short selling

**Q1.** Short 0.2 of $100,000 in TLT at $100; it pays a $0.30 dividend. What happens to NAV?
**Q2.** A 0.5% borrow fee on an average 0.3 of NAV short: what does it cost a year? At 3%?

*Avi:* Didn't follow the questions, and asked whether they were implementation details or a
knowledge test.

*Feedback:* Teaching questions, but Q1(b) wrongly asked whether the engine's formula handles it
(that's for me to check). Answers: the short pays the dividend, 200 shares × $0.30 = −$60,
and the total-return formula gets this automatically (+0.3% × −0.2). The fee costs 0.5% × 0.3
= 0.15% of NAV a year; at 3% it's 0.9%, more than all trading costs.

**Result:** long/short Sharpe 0.42 vs 0.76 long/flat. Shorts lost about 1.2% a year (whipsaws
against assets that drift up) but made money in 2008 (+18.1% total vs +8.7%), Covid and 2022,
turned monthly skew positive and correlation to SPY negative (−0.25). Better insurance, worse
standalone strategy. Decision: keep long/flat for now.

## 2026-12-05: Order planning (the band's edge, full exits)

NAV $100,000, band 0.02 for both questions.

**Q1.** You hold $18,000 of SPY and its new target weight is 0.20. Trade?

*Avi:* No, because the gap is exactly 0.02.

*Feedback:* Right on paper: the rule trades only when $\lvert \text{target} - \text{held} \rvert$
is *more than* the band, and $0.20 - 0.18 = 0.02$ is not. In code it's different: in floating point `0.20 - 0.18` is
`0.020000000000000018`, which *is* more than 0.02, so the engine would trade (buy $2,000, all
the way to the target, not just to the band's edge). An exact tie is decided by rounding noise.
That doesn't matter for money, since live weights come from prices and are almost never
exactly on the edge. What matters is that the backtest and the live order planner use the
very same rule, so they agree even on edge cases.

**Q2.** You hold $1,500 of TLT (0.015 of NAV) and its new target is 0. (a) The band alone says
don't trade. What does the full-exit rule say? (b) Should the order be "sell $1,500" or "sell
every share I own"?

*Avi:* (a) Trade, and exit fully. (b) Every share: if the price rises between the decision and
the fill, selling $1,500 leaves some TLT behind.

*Feedback:* Both right. The other direction matters too. Say you hold 15 shares at $100:
- If TLT rises to $102 by the fill, "sell $1,500" sells 14.71 shares and leaves 0.29 ($30).
- If it falls to $98, "sell $1,500" is 15.31 shares, more than you own. A cash account rejects
  it, and a margin account could open a tiny short.

"Sell all 15 shares" is right at any price. So orders are normally dollar amounts (ADR 0003),
but a full exit is a share quantity.

**Decision (risk limits):** 16% of weekly rebalances trade more than the 0.5 of NAV daily
turnover limit. Avi chose to scale every order down by one factor to fit, with the backtest
applying the same rule (option B, ADR 0014), rather than halting those weeks (A) or raising the
limit (C).
After that scaling, 6 of 890 rebalances still have one order above the $25,000 order-size limit
(largest 0.26 of NAV). Avi chose to **halt** those weeks rather than scale them too, so the
order-size check stays a hard tripwire for errors.

## 2026-12-06: The risk limits in the backtest (slice 2b)

**Q (prediction).** The backtest had no turnover cap and a Sharpe of 0.76. 16% of weekly
rebalances trade more than 0.5 of NAV, and about 6 would halt on order size. What do the two
rules do to the Sharpe?

*Avi:* Lower it noticeably.

*Feedback:* A natural guess, but the turnover cap barely moved it: 0.758 → 0.761. Why:
- Only 144 of 898 rebalances (16%) hit the cap, and the median scale factor was 0.80. A typical
  capped week trades 80% of its plan and the last 20% a week later.
- The signals look back 1, 3, 6 and 12 months. One week is a small slice of that, so next
  week's target is nearly the same and being a week late costs little.
- Some postponed trades were never needed, because the target moved back in the meantime.
  Turnover fell from 13.9x to 13.0x NAV a year and costs from $19,840 to $18,534.

The delay and the savings roughly cancel. The general lesson: a slow strategy can tolerate slow
execution. A strategy with days-long signals would pay far more for the same cap.

**Decision (where the limits live):** Avi chose the strategy YAML, as fractions of NAV
(`backtest.max_daily_turnover: 0.5`, `backtest.max_order_weight: 0.25`), so they're in the
config hash. A test checks they match paper.yaml.

**Finding: the order-size halt was blocking exits.** Without the turnover cap the halt *raised*
the Sharpe to 0.80, which was suspicious for about 20 events. Every halted rebalance turned out
to be a full exit: selling a position held at the 25% cap (TIP, IEF, UUP) that had drifted just
above 0.25 of NAV, e.g. TIP held at 0.252 with target 0 on 2020-03-16. The $25,000 limit equals
the largest position, so it blocked risk-reducing exits, and kept blocking them week after week
(the position stayed too big to sell). The Sharpe gain was mostly luck: about half of it came
from keeping TIP through March 2020, which recovered.

**Decision (risk limits):** Avi chose to exempt exits from the order-size check, in live and in
the backtest (ADR 0014). An exit can only sell what's held, and the limit still guards buys and
dollar sells. With positions capped at 0.25 the limit now never binds in the backtest. Final:
Sharpe 0.76, deflated Sharpe 99.6% over 33 distinct configs.

## 2026-12-07: Reconciliation (slice 3)

**Q (reconciliation).** Arjuna's records say the account should hold 100 SPY. SPY is $500 and
the account is worth $100,000. The broker reports 103 SPY. The tolerance is 0.01 of NAV per
asset, and the runner halts only above it. What should the runner do?

*Avi:* Halt and alert.

*Feedback:* Right. The gap is 3 shares × $500 = $1,500, which is 0.015 of NAV: above 0.01.
- Carrying on would trade from a picture of the account that something unknown has changed.
- Trading the 3 shares away would be worse. If the record is the wrong side (shares moved in by
  hand, say), it undoes a real decision. If the account is wrong (an order Arjuna didn't send),
  it hides the evidence. Only a person can tell which (CLAUDE.md rule 6).
- At 101 shares the gap would be 0.005, inside the tolerance: carry on. The planner sizes from
  the broker's real 101 shares, and the record keeps its own count. So if SPY is later sold in
  full, the record is left at −1 share and the next run halts on it after all
  (docs/concepts/reconciliation.md).

Shares are compared, not weights, because a deposit changes every weight but no share count.

**Decision (adopting the broker's positions):** Avi chose a command,
`arjuna positions accept --env paper --reason "..."`. It copies the broker's positions into the
record, needs a reason, is logged and alerts, and is refused while today's orders may still
fill. It's for a first run on an account that already holds shares, or after a person has
investigated a halt. The runner never calls it.

## 2026-12-07: The Alpaca paper adapter (slice 4)

**Decision (library):** Avi chose plain `httpx` over `alpaca-py`. alpaca-py sets no network
timeout, so a stuck connection would hang the submit job, and it brings four extra packages.
The adapter needs only five API calls (ADR 0018).

**Decision (sells first):** Avi chose to make the buys wait until the sells have filled.

*Why it matters:* the planner sizes the buys assuming the sells' cash is there. A sell's cash
only arrives once it fills. Two kinds of account:
- A **margin account** can borrow, so a buy for more than the cash on hand still goes
  through. Alpaca paper accounts are margin accounts.
- A **cash account** can only spend cash it has, so it can refuse that buy.

Example: hold $10,000 of CCC and $0 cash. The rebalance sells all the CCC and buys $10,000 of
AAA. Sent a second apart, the AAA buy reaches the broker while the CCC sell is still filling: a
cash account sees $0 and refuses it. Waiting for the sell makes paper behave like the small
live account will need to.

**Decision (ARJUNA_ENV):** `.env.example` now sets `ARJUNA_ENV=paper`, and Avi edits his own
`.env` to match. The gate stays strict.

## 2026-12-08: Implementation shortfall

**Q1 (sign).** The backtest trades at the open. You buy VNQ: open $90.00, filled at $90.09. You
sell UUP: open $28.00, filled at $28.03. How did each fill do against the open?

*Avi:* The buy cost 10 bp; the sell gained about 11 bp.

*Feedback:* Right. Whether a higher price is bad depends on the side: a buyer wants it low, a
seller wants it high. So the shortfall is $s \times (\text{fill} - \text{open}) / \text{open}$ with
$s = +1$ for a buy and $-1$ for a sell: $+0.09/90$ = +10 bp (a cost), $-0.03/28$ = −10.7 bp (a gain).

**Q2 (summing up).** Two fills: $1,000 at 30 bp and $50,000 at 2 bp. One number for the month?

*Avi:* About 2.5 bp, weighting by dollar size.

*Feedback:* Right: $(1{,}000 \times 30 + 50{,}000 \times 2) / 51{,}000 \approx 2.5$ bp. In dollars the small fill cost
$3 and the big one $10, so the plain average of 16 bp would overstate the real cost six-fold.
The weighted figure is simply dollars lost / dollars traded.

**Then compare it with the backtest's own charge** for the same trades (VNQ: 1.0 spread + 1.5
slippage + 2.0 post-open allowance = 4.5 bp). Realised above that, month after month, means
the backtest's costs are too low. But it takes hundreds of fills to resolve a couple of bp
(docs/concepts/implementation-shortfall.md), so a few months of paper can catch a big error,
not fine-tune a small one.

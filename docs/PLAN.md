# Arjuna — Spec & Roadmap

## 1. Strategy v1: multi-asset trend following with vol targeting

### Universe (configurable, in `configs/universes/`)
Default `us_etfs.yaml` covers the main asset classes:
- Equities: SPY, QQQ, IWM, EFA, EEM
- Bonds: IEF, TLT, TIP
- Commodities/gold: GLD, DBC
- Dollar: UUP
- Real estate: VNQ

> **UK caveat:** UK retail investors are often blocked from buying US-domiciled ETFs at UK-regulated brokers because of
> product-disclosure (KID/PRIIPs, now being replaced by the FCA's CCI regime) rules. Check what your live broker actually allows before
> going live. `ucits_etfs.yaml` maps each sleeve to an LSE-listed UCITS equivalent, so switching universes is a config change.

### Signal
For each asset $i$ and each lookback $L \in$ `signal.lookbacks` (default `[21, 63, 126, 252]` trading days),
with $r_{t-L,t}$ the asset's total return over the last $L$ sessions and $\sigma_i$ its annualised vol,
`signal_type: sign` gives

```math
s_{i,L} = \operatorname{sign}\left(r_{t-L,t}\right)
```

and `signal_type: scaled` gives

```math
s_{i,L} = \frac{1}{2}\operatorname{clip}\left(\frac{r_{t-L,t}}{\sigma_i \sqrt{L/252}},\ -2,\ 2\right)
```

The final signal $s_i$ for each asset is the average of $s_{i,L}$ across lookbacks, so it lies in $[-1, 1]$.

**Insufficient history (decided 2026-11-26):** an asset gets no signal (NaN, so weight 0) until *every* lookback, and its vol estimate, has enough data. Early in the backtest that means fewer assets (e.g. UUP until ~March 2008). Never average over only the available lookbacks.

**Data gaps (decided 2026-11-30):** a session missing *after* an asset's first bar (a vendor gap, or data that stops early) is never tolerated. Building the price panel raises `PanelGapError`; the backtest refuses to run and the live runner halts and alerts without trading. Fix the data, then rerun (ADR 0005).

### Volatility estimate
EWMA of daily returns with `vol.halflife` (default 60 days), annualised. Floor it at `vol.min_vol` so that very low-vol assets don't get huge positions.

**One $\sigma$ everywhere (decided 2026-11-30):** the *floored* vol is used both in sizing and in the `scaled` signal. Below 5% we don't trust the estimate, so we don't use it to judge trend strength either. This only matters for `scaled` when raw vol < 5% (since 2008: TIP 45% of days, IEF 21%, UUP 5%), and can only make those positions smaller. It is not a sweep parameter.

### Sizing
Per asset, with $\sigma_{\text{target}}$ = `sizing.target_vol` (a naive equal-risk split that ignores correlation):

```math
w_i = s_i \cdot \frac{\sigma_{\text{asset}}}{\sigma_i}, \qquad \sigma_{\text{asset}} = \frac{\sigma_{\text{target}}}{\sqrt{N}}
```

- Portfolio overlay (`sizing.portfolio_scaling: true`): estimate the covariance (EWMA), then scale all weights so ex-ante portfolio vol $= \sigma_{\text{target}}$.
- Constraints:
  - `max_weight_per_asset`
  - `max_gross_leverage` (default 1.0)
  - `allow_short` (default **false**: long/flat). Starting long/flat works with a cash account and needs no margin.
- **Implementation details (2026-12-01, `portfolio/`, ADR 0006):**
  - $N$ is $N_t$, the number of assets with a signal at $t$ (late listings join when they get one). Long-only zeroes negative signals but they still count in $N$.
  - Order: long-only on the signal → per-asset sizing → overlay → per-asset cap → gross cap. Long-only goes first so the overlay measures the positions actually held; the gross cap scales the whole row proportionally (keeps the risk balance).
  - The overlay's covariance is $\Sigma = D \rho D$: EWMA correlation $\rho$ (half-life `vol.halflife`, zero-mean), with the *floored* vols on the diagonal of $D$. A day whose correlation matrix isn't positive semi-definite is repaired by eigenvalue clipping (never needed on the real data).
  - Constraints win over the target: a capped book runs below `target_vol` (real data: median ex-ante vol 7.7%).
- **Overlay scales both ways (decided 2026-12-03):** when the book is quieter than target the overlay scales weights *up* ($k \gt 1$), not only down. The caps still bound it. Since 2008 $k \gt 1$ on 52% of days, mostly when few assets have positive signals (30 Jun 2022: $k = 3.18$, DBC 0.056 → 0.177; with down-only it would have stayed at 0.056).
- **Scale-up capped at 2× (decided 2026-12-03, code review):** `sizing.max_overlay_scale` (default 2.0) limits $k$ on the way up; down is unlimited. Without it, a lone held asset is sized to $\sigma_{\text{target}} / \sigma$ whatever its signal, so +0.05 and +1 give the same position (154 days since 2008). The cap binds on 15% of days; 30 Jun 2022 becomes DBC 0.111, UUP 0.25.

### Rebalancing
- `rebalance.frequency: weekly` (default; signals are computed on the last trading day of the week).
- **No-trade band:** only trade asset $i$ if $\lvert w_{\text{target}} - w_{\text{current}} \rvert \gt b$, where the band $b$ is `rebalance.band` (default 0.02). This is the main turnover control.
- **Full exits always trade (decided 2026-12-05):** if $w_{\text{target}} = 0$ and $w_{\text{current}} \ne 0$, sell it all, even inside the band; otherwise a sold-out trend can strand up to 0.02 per asset. The band is judged against holdings at the decision close; traded assets go to target at the open (ADR 0008).
- Signal at the close of $t$, execution at the open of $t+1$. Paper/live send notional `day` market orders a few minutes after the open; the backtest fills at the open plus extra slippage (ADR 0003).

### Costs (`backtest/costs.py`)
Per-asset `half_spread_bps` + `slippage_bps` + `commission_per_share` (0 for Alpaca), plus `backtest.extra_slippage_bps` (default 2) on every trade for post-open fills (ADR 0003). The report must always show both gross and net results, plus the **cost drag**.

### Benchmarks
SPY buy-and-hold, 60/40 SPY/IEF (rebalanced monthly), and an equal-weight universe.

**Shorts measured (2026-12-05, ADR 0013, docs/concepts/short-selling.md):** the engine can now model short positions with a borrow fee (research only; `allow_short` stays false). Long/short over 2008 to 2026: Sharpe 0.42 vs 0.76 long/flat, but correlation to SPY −0.25 vs 0.26 and gains in 2008, Covid and 2022. **Decided 2026-12-05: stay long/flat for now** (better standalone Sharpe, works in a cash account); revisit if the portfolio role (crisis hedge) becomes the priority.

## 2. Metrics (`backtest/metrics.py`)
CAGR, annualised vol, Sharpe, Sortino, max drawdown and its duration, Calmar, annual turnover, cost drag, % time invested, monthly returns heatmap, rolling 1y Sharpe, and correlation to SPY. Also report crisis-period returns (2020-03, 2022) separately: trend following's selling point is "crisis alpha".

Implemented 2026-12-05 (ADR 0009): risk-free rate 0 (cash earns 0%), benchmarks run through the same engine and costs, and every `arjuna backtest` run is appended to the trial ledger (`data/trial_ledger.jsonl`), brought forward from Phase 3.

## 3. Robustness toolkit (`research/`)
- **Parameter sweep:** a grid over any config path(s) → heatmap of Sharpe. Look for a **plateau, not a peak**. Implemented 2026-12-05 (ADR 0010): `--param PATH=YAML_LIST`, one or two parameters, every point in the ledger, plus a *neighbourhood Sharpe* heatmap (mean of each cell and its neighbours) to tell a plateau from a peak.
- **Walk-forward:** rolling or anchored train/test windows. Choose parameters in-sample, apply them out-of-sample, and stitch the OOS returns together. Report the OOS/IS Sharpe ratio. Implemented 2026-12-05 (ADR 0011): calendar-year test windows, best net Sharpe chosen on the training years, compared with the un-tuned base config over the same years.
- **Trial ledger:** an append-only record of every run (config hash, dates, Sharpe, skew, kurtosis, number of observations).
- **Deflated Sharpe Ratio** (Bailey & López de Prado, 2014). Uses $N$ from the ledger plus the skew and kurtosis of returns, and gives the probability that the true Sharpe is $\gt 0$ after accounting for selection across trials. Implemented 2026-12-05 (ADR 0012): $N$ = distinct config hashes, the luck bar uses the spread of Sharpe across those trials, and `arjuna backtest` prints it.
- Optional later: Probability of Backtest Overfitting (CSCV), and a block bootstrap of returns for Sharpe confidence intervals.

## 4. Live/paper runner (`live/runner.py`)
Steps on each scheduled run:
1. Check the trading calendar. Exit if it's not a rebalance day.
2. Check the kill switch. If it's engaged, or the check errors, exit and alert.
3. Pull fresh daily bars, then compute target weights with the *same* strategy function. If the price panel has a gap (`PanelGapError`), halt and alert without trading (ADR 0005).
4. **Reconcile** broker positions against the last stored expected positions. If they differ beyond tolerance, halt and alert.
5. Plan orders (band, rounding, min notional), then run pre-trade risk checks:
   - max order notional: an order above it halts the whole rebalance and alerts, except an exit (a share-count sell), which can only sell what's held (ADR 0014)
   - max daily turnover: if a rebalance would trade more, every order is scaled down by one factor to fit, and the backtest applies the same rule (ADR 0014; measured 2026-12-06: Sharpe 0.758 → 0.761, 144 of 898 rebalances scaled)
   - max gross leverage
   - allowed-symbols whitelist
6. Submit orders, or skip this step if `--dry-run`. This is a separate **submit** job a few minutes after the next open: re-check the kill switch, reconcile, recompute notionals from current NAV, re-run the pre-trade checks, then send fractional notional market orders (`time_in_force=day`). Symbols must be `fractionable` on Alpaca (ADR 0003).
   - The first rebalance from cash may use `--initial-deployment`, which swaps in `risk.initial_deployment_max_turnover` only if the account holds no positions (ADR 0002).
7. Persist targets, orders and (on the next run) fills. Send a summary alert.

*Built in Phase 4 slice 3 (ADR 0017):*
- The runner is two jobs: `arjuna run --env paper --step plan` after the decision close, and
  `--step submit` between 1 minute after the next open and 30 minutes before its close.
- Reconcile runs in both jobs, before anything else touches the account. Expected positions
  are a baseline plus the fills of Arjuna's own orders.
- Orders are recorded before they are sent. A retried submit counts orders the broker already
  has as sent, and counts their turnover against the day's cap.
- A person adopts the broker's positions with `arjuna positions accept --reason ...`.
- `arjuna kill-switch status|engage|disengage`.
- Records are local JSON in `data/state/<env>/` until Phase 5.
- **Phase 5:** run the plan job early on the morning of $t+1$, once bar $t$ is in the cache and
  final.

*Built in Phase 4 slice 4 (ADR 0018):*
- `execution/alpaca.py`: the Alpaca paper broker over plain `httpx`, with timeouts. A refusal
  whose id Alpaca already has counts as already sent.
- Before sending, every symbol must be active, tradable and fractionable at Alpaca.
- Sells go first, and the buys wait (up to 2 minutes) until the sells have filled.
- Paper only: the live broker is refused until Phase 8.

### Tracking error (key paper-trading output)
A daily job compares paper fills against the prices the backtest assumed, giving the **implementation shortfall** in bps.

*Built 2026-12-08 (ADR 0019, docs/concepts/implementation-shortfall.md):* the runner saves each
finished batch's fills, and `arjuna shortfall --env paper` compares them with the cached
official open, dollar-weighted, next to the backtest's modelled cost. Phase 5 runs it daily.

## 5. AWS architecture (CDK, `infra/`)
- **EventBridge Scheduler** → **Lambda (container image)** for the runner, on two schedules: **plan** Mon–Fri at 21:30 UK time, after the US close (the runner decides whether it's a rebalance day), and **submit** at ~09:31 America/New_York on the next trading day. Set the schedule's timezone to New York, not UK: the US and UK change clocks on different dates, so a fixed 14:31 UK time drifts by an hour for a few weeks each year.
- **S3:** a Parquet data cache, backtest reports, and the frontend's static build.
- **DynamoDB** (on-demand), single-table: runs, targets, orders, fills, positions snapshots, and the kill-switch flag.
- **Secrets Manager:** broker API keys, with separate secrets for paper and live.
- **API Gateway HTTP API → Lambda (FastAPI + Mangum)** for the frontend.
- **CloudFront** in front of the S3 frontend. **Cognito** user pool with a single user, because the frontend can toggle the kill switch.
- **CloudWatch alarms** (runner errors, runner didn't run, reconciliation failure) → **SNS** email to Avi.
- Optional later: a scheduled Fargate task for heavy sweeps/walk-forwards, so laptop runs aren't needed.

## 6. Frontend (light)
Pages:
1. **Dashboard:** equity curve (paper/live vs. backtest replay), current weights vs. targets, latest run status, kill switch toggle (with a confirm dialog).
2. **Backtests:** list of runs from the trial ledger. Click one to see its metrics, equity curve and drawdown chart.
3. **New backtest:** pick a strategy config, override a few params, launch it (async), and view the result.
4. **Orders/fills:** a table with implementation shortfall.

## 7. Roadmap

| Phase | Deliverable | Done when |
|---|---|---|
| 0 | Scaffold: uv, ruff, mypy, pytest, CI, config schema + loader | `uv run pytest` passes in CI |
| 1 | Data layer: Tiingo daily bars (raw + dividends/splits, ADR 0004), Parquet cache, trading calendar | Cached history for the universe; calendar tests pass |
| 2 | Signals, vol, sizing, strategy, backtest engine, costs, metrics, CLI | `arjuna backtest` prints a report; no-lookahead test passes |
| 3 | Research: sweep, walk-forward, trial ledger, DSR | Sweep heatmap and walk-forward OOS report produced (done 2026-12-05) |
| 4 | Broker interface, SimBroker, Alpaca paper adapter, order planner, risk checks, local runner | `arjuna run --env paper --dry-run` prints sensible orders (done 2026-12-07) |
| 5 | AWS: CDK stacks, scheduled runner, storage, secrets, alarms | Runner trades paper on schedule; an alert arrives on failure |
| 6 | API + frontend | Dashboard live behind Cognito |
| 7 | **Paper period ≥ 3 months** + tracking-error report | Shortfall understood; paper results consistent with backtest |
| 8 | Live, small fixed capital (human-gated) | Avi explicitly approves |

## 8. Later strategy ideas (plug in via `strategies/registry.py`)
- Volatility risk premium: defined-risk XSP/SPX put spreads (reuse the MC pricing engine for Greeks).
- Pairs / stat-arb: Kalman hedge ratio + OU spread.
- Strategy-level portfolio: allocate risk across strategies.

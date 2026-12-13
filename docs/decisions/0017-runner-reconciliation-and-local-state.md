# 0017: The runner, reconciliation and local state

- **Status:** accepted, Phase 4 slice 3. Reconciliation and adopting positions: Avi
  (learning log 2026-12-07). Everything else: engineering.
- **Date:** 2026-12-07

## Context
The strategy, order planner and pre-trade checks exist (ADRs 0007, 0014, 0016). Paper and live
need something that runs them on a schedule, knows what the account *should* hold, and stops
safely when anything is off: CLAUDE.md rules 1 (live gates), 5 (kill switch) and 6 (reconcile,
never fix by trading).

## Decision

### Two steps (`live/runner.py`)
- **plan**, after the decision close. The decision date is the latest session whose close has
  passed (New York time). If it isn't a rebalance day, nothing happens. Otherwise: kill switch,
  settle and reconcile, price history up to the decision close, then the strategy's targets
  and the band's choice of symbols (`choose_trades`). The plan is saved for the next session.
  Once orders for that session have gone out, planning it again halts: a re-plan would see a
  part-traded account and could change what a retry of the submit trades.
- **submit**, after the next open. It loads today's plan and then checks, in order:
  - The time is inside the window: 1 minute after the open to 30 minutes before the close. Too
    early would size from the previous close. Too late, a day order might not fill.
  - The strategy config is unchanged since the plan (config hash).
  - Kill switch, then settle and reconcile again.
  - `plan_orders` sizes the orders from the account now, and `check_orders` checks them.

  Then the orders are recorded and sent one at a time. The first refusal stops the rest.
- **Halts:** a halt alerts and raises `RunHaltedError`; nothing after it runs.
- **Dry runs** do every step but save and send nothing. They note (rather than stop for) the
  kill switch and the schedule.
- **Gross cap:** `max_gross` = the smaller of the strategy's cap and the environment's limit.

### What the account should hold
- **Expected positions** are a baseline plus the fills of Arjuna's own orders.
- **Order batches are recorded before sending** (write-ahead), so after a crash mid-send there
  is a record of everything that might have reached the broker.
- **Finished batches:** a batch is finished once its trade date's close has passed, because day
  orders end at the close. Its fills are then added to the expected positions for good. That
  happens in one write, which also stores the list of applied trade dates, so a crash or a
  rerun can't apply a batch twice.
- **Unfinished batches** (today's) count provisionally, for that comparison only.
- **Reconciliation** (`live/reconcile.py`, `docs/concepts/reconciliation.md`):
  - For each symbol, the gap is
    $\lvert \text{broker shares} - \text{expected shares} \rvert \times \text{price} / \text{NAV}$. Any gap above
    `risk.reconcile_tolerance` halts, and nothing is traded.
  - A position the record has but the broker lacks is always a mismatch.
  - Shares are compared, not weights, so a deposit or withdrawal is not a mismatch.
- **First run:** with no record, an empty account starts an empty record. An account that holds
  shares halts.
- **Adopting the broker's positions** is a human decision:
  `arjuna positions accept --env paper --reason "..."`.
  - It needs a reason, and it is logged and alerted.
  - It is refused while a batch may still fill.
  - The runner never calls it.

### Retrying a submit
Order ids are `{env}-{trade date}-{symbol}` (ADR 0016), so a retry builds the same ids.
- **Duplicates:** the broker refuses a reused id (`DuplicateOrderError`), and the runner counts
  that as already sent.
- **The day's cap:** what the earlier attempt already traded today counts against today's
  turnover cap. Without that, a retry could trade up to a second full cap on the same day. The
  cap left over is applied to every remaining trade, including the leftovers of orders already
  sent, which then come back as duplicates. So a retry slightly under-trades rather than
  over-trades. If no cap is left, it halts.
- **A refused order's id:** an order the broker accepted and then refused keeps its id, so a
  retry counts it as already sent. The fills then show it never traded, and reconciliation
  stays consistent. That symbol waits for the next rebalance. (At Alpaca a retry halts on such
  an order instead, and one refused on the spot can be sent again: ADR 0018.)

### Records (`storage/`)
- `RunStore` protocol: plans, order batches, expected positions.
- `InMemoryRunStore` for tests and simulated dry runs.
- `LocalRunStore` for local runs: JSON under `data/state/<env>/`. Each file is written as a temp
  file and renamed over the old one (atomic). A malformed file is a `StoreError`, and the
  runner halts on it.
- DynamoDB comes in Phase 5.

### CLI
- **Live gates** (`live/gates.py`): `--env live` needs `ARJUNA_ENV=live`, `--confirm-live` and
  `live.enabled: true`, dry runs included, since a dry run still reads the live account.
  - `ARJUNA_ENV` naming a different environment from `--env` is refused.
  - `--confirm-live` on a non-live run is refused too.
- **`arjuna run --env paper --step plan|submit`** runs one step.
  - `--dry-run` does both steps by default.
  - `--sim` (dry runs only) uses an all-cash `SimBroker` at `backtest.initial_capital`, priced at
    the decision close, with an in-memory store.
  - `--as-of DATE` (dry runs only) decides at that session's close.
  - The Alpaca brokers are refused until slice 4.
- **`arjuna kill-switch status|engage|disengage`.** Engaging needs no reason; disengaging does.
- **`arjuna positions show|accept`.**
- **Alerts** are log lines (`LogAlerter`) until Phase 5 sends them by email.

## Consequences
- **Mutation-tested:** each safety behaviour was broken on purpose and a test caught it. That
  covers write-ahead, duplicates, the retry cap, provisional fills, the kill switch, the
  window, reconcile, a config change, stale data, dry-run saving, accept timing, and no record
  with positions.
- **Unexpected errors:** an error the runner doesn't expect (a bug) raises with a traceback
  rather than alerting. Phase 5 must alarm on a failed run, not only on alerts.
- **Plan-job timing (Phase 5):** `data update` fetches bars up to the session before today, so a
  plan job in the UK evening (just after the US close) lacks bar $t$. Tiingo's end-of-day
  prices may not be final then either. The runner halts on stale data rather than plan on old
  prices. **Run the plan job in the early morning of $t+1$, before the open.**
  - Locally, use `--as-of` for a dry run on the latest cached session.
- **Positions outside the universe:** a symbol held at the broker but outside the universe has
  no target. If the record expects it, planning errors and halts ("held symbols with no
  target"). If the record doesn't, reconciliation halts first. Either way a human looks.

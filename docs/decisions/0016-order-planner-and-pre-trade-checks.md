# 0016: Order planner and pre-trade checks

- **Status:** accepted (engineering), Phase 4 slice 2. The limits' behaviour is ADR 0014 (Avi).
- **Date:** 2026-12-05

## Context
Target weights have to become orders that a cash account at Alpaca will accept, and that match
what the backtest does (CLAUDE.md: one strategy, three modes). Orders are sent a few minutes
after the open, as dollar amounts (ADR 0003), and the pre-trade limits decided in ADR 0014 apply.

## Decision
- **Shared rules:** the band and the buy fit move from the engine into `portfolio/rebalance.py`,
  alongside `turnover_scale`. The engine and the planner import the same functions (a test
  checks they're the same objects), so edge cases come out the same in both.
- **Two steps, like the engine** (`execution/order_planner.py`): `choose_trades` applies the
  band to the account at the decision close; `plan_orders` sizes those trades from the account
  after the open: to target, buys fitted to the cash, then one turnover factor for everything.
- **Orders:** a full exit sells shares (× the turnover factor, so it can never oversell); every
  other order is dollars rounded down to whole cents, at least $1 (smaller trades are dropped
  and listed). Sells go first. When the account is fully invested, the buys can come up a little
  short of cash: each sell rounded down to the cent, and each sell too small to place (under
  $1), raises less than the buy fit counted on. That shortfall comes off the largest buy. A
  bigger one (max_gross above 1, borrowed cash) is an error, not a silently dropped position.
- **Order ids** are `{env}-{trade date}-{symbol}`, e.g. `paper-20261207-SPY`
  (`rebalance_order_prefix`). They stay the same if a rebalance is retried, so the broker
  refuses an order already sent. A run_id would change on every retry and let duplicates
  through. The runner (slice 3) treats an "id already used" rejection as already sent.
- **Inputs:** targets must be finite and $\ge 0$ (long/flat), and every held symbol needs one;
  otherwise it's an error (reconciliation should have caught it first).
- **Live costs:** the buy fit uses zero cost rates, because Alpaca charges no commission and
  the spread shows up in the fill price.
- **Pre-trade checks** (`risk/limits.py`, `check_orders`) run on the whole plan before anything
  is sent and list every breach. Any breach halts the rebalance; nothing is adjusted. They
  check: allowed symbols, one order per symbol, the order size (exits exempt, ADR 0014),
  every sell is of a symbol held
  and for no more than is held (in shares or in dollars), turnover and gross
  exposure (with a cent per order of rounding allowance), and that the plan was sized from this
  account's NAV. `turnover_limit` applies ADR 0002: the initial-deployment cap needs the flag
  *and* an empty account.

## Consequences
- A property test runs random accounts and targets through the planner, the checks and
  `SimBroker`: the checks always pass, and a cash account never rejects an order.
- Since slice 2b the backtest applies the same turnover scaling and order-size rule
  (ADR 0014), so heavy weeks match between backtest and planner.
- If prices move against us between sizing and filling, a fully invested rebalance can end with
  a buy rejected for cash. Slice 4 kept no buffer and made the buys wait for the sells
  (ADR 0018).

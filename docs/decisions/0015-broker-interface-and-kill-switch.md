# 0015: Broker interface, SimBroker and a fail-closed kill switch

- **Status:** accepted (engineering), Phase 4 slice 1.
- **Date:** 2026-12-05

## Context
The same strategy runs against different brokers: simulated in tests and dry runs, Alpaca paper,
later Alpaca live. CLAUDE.md requires every order path to check the kill switch first and send
nothing if the check fails (rule 5), and tests must never touch a real broker (rule 4). Orders
are dollar amounts (ADR 0003), but a full exit has to be a share quantity: a dollar amount
leaves a remainder if the price rises before the fill and oversells if it falls (learning log,
2026-12-05).

## Decision
- **Objects** (`execution/broker.py`, frozen dataclasses): `Order`, `Fill`, `Position` and
  `AccountSnapshot` (cash and positions, giving NAV and weights). An `Order` has exactly one of
  `notional` (whole cents) or `qty` (shares, sells only, for exits: all the shares, or a
  fraction of them when ADR 0014 scales the rebalance). Its `client_order_id` (at most 48
  characters, Alpaca's limit) must be unique; with a prefix that stays the same across retries
  (ADR 0016), a retried submit can't send the same order twice. `side` is stored as a `Side`
  even if given as "buy"/"sell", because code compares it with `is Side.BUY`. Amounts are
  floats in USD; the order planner rounds to cents.
- **`Broker`** is an abstract base class with `account()`, `submit(order)`, `_send(order)` and
  `fills(ids)`. `submit` is `@final` (mypy rejects an override). It checks the kill switch
  before *each* order and only then calls `_send`, which each broker implements. A test scans
  `src/` to check that nothing else calls `_send`.
- **Kill switch** (`risk/kill_switch.py`): `KillSwitch.is_engaged()` is False only when the store
  holds an explicit `engaged: false`. A switch never set, an unreadable store, a malformed
  record or any exception counts as engaged, and `is_engaged()` never raises. `submit` also
  treats an exception from the check itself as engaged. Disengaging needs a reason; engaging
  never fails for want of one (stopping must always work). Both are logged. Stores: in memory
  (tests), a JSON file written through a temp file of its own and an atomic rename
  (`data/kill_switch.json`, local runs), DynamoDB (Phase 5).
- **`SimBroker`** (`execution/sim.py`): an in-memory cash account. It fills market orders at
  once at the prices given to `set_prices`, and refuses what Alpaca would: no price, a buy
  above the cash, a sell above the shares held, a reused id. A refused order changes nothing.
  Cash is kept in whole cents, as at a real broker (a sale of shares is credited to the nearest
  cent); without that, float drift made a $216.68 buy fail against $216.6799999 of cash.

## Consequences
- A new setup sends no orders until someone disengages the switch on purpose. The command for
  that comes with the runner (slice 3).
- One store read per order: about 15 reads a rebalance, negligible on DynamoDB.
- The Alpaca adapter (slice 4) only implements `account`, `_send` and `fills`; the kill-switch
  check comes with the base class.

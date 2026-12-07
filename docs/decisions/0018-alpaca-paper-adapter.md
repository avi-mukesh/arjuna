# 0018: The Alpaca paper adapter, and buys that wait for the sells

- **Status:** accepted, Phase 4 slice 4. Library, waiting for the sells and `ARJUNA_ENV`: Avi
  (learning log 2026-12-07). Everything else: engineering.
- **Date:** 2026-12-07

## Context
The runner (ADR 0017) talks to a `Broker`. Slice 4 adds the real one for paper trading:
Alpaca's paper API. ADR 0003 requires fractional notional market orders with
`time_in_force=day`, and every symbol fractionable. ADR 0016 left open whether to keep a cash
buffer for buys.

## Decision

### Plain httpx, not alpaca-py (Avi)
`execution/alpaca.py` calls Alpaca's REST API with `httpx`, like the Tiingo adapter (ADR 0004).
- alpaca-py sets no network timeout, so a stuck connection would hang the submit job. It also
  brings `requests`, `websockets`, `msgpack` and `sseclient`, and its fields are strings anyway.
- The adapter needs five calls: account, positions, place an order, look an order up by its
  `client_order_id`, and an asset's details. Each has a 15-second timeout.
- Tests run against a fake Alpaca on httpx's mock transport, so they check the real request
  bodies and status codes.

### What the adapter does
- **Account:** cash plus long positions at Alpaca's `current_price`. An account that isn't
  `ACTIVE`, is blocked, or isn't in USD is an error, and so is a short position: the run halts.
- **Orders:** `type=market`, `time_in_force=day`. A dollar amount is sent to the cent; an exit's
  shares are rounded *down* to Alpaca's 9 decimal places, so it never sells more than is held.
- **Telling a reused id from a refusal:** on any refusal, the adapter looks the id up. If Alpaca
  has an order with it, it was sent before (`DuplicateOrderError`), whatever the refusal says.
  This doesn't depend on the wording of Alpaca's message. One exception: if Alpaca holds that
  order as `rejected`, it's treated as a refusal and the run halts. It might be this very
  refusal kept under the id, and a refused order must never pass as sent.
- **Not a refusal:** a timeout, a 5xx or a rate limit (429) is a `BrokerError`: the order may or
  may not have arrived. The runner halts, and a retry is safe (same ids, ADR 0016).
- **Refused on the spot:** as far as we know, an order Alpaca refuses when it's sent (e.g. HTTP
  403, not enough buying power) creates no order, so its id stays free and a retry sends it
  again. The first real refusal will confirm it; if Alpaca does keep it, as `rejected`, the run
  halts on it anyway (above).
- **Accepted, then rejected:** a retry meets the id again and finds it `rejected`, so the retry
  halts there. ADR 0017 counted such an order as already sent; at Alpaca a person looks
  instead. It's rare (the exchange refusing an order Alpaca had accepted).
- **Fills:** `filled_qty` at `filled_avg_price`, so far. A partial fill counts what has filled.
  An id Alpaca doesn't know (never arrived) has no fills.
- **Symbols:** before any order of a rebalance is sent, every symbol must be `active`,
  `tradable` and `fractionable` (ADR 0003). Otherwise the rebalance halts as a pre-trade check.
- **Paper only.** The adapter knows only the paper URL. The CLI refuses `alpaca_live` until
  Phase 8, on top of the three live gates.
- **Keys:** `ALPACA_PAPER_API_KEY` and `ALPACA_PAPER_SECRET_KEY`, sent only in headers and never
  in logs, errors or `repr`.

### The buys wait for the sells (Avi)
Sells go first. Their cash only arrives once they fill, usually within seconds. Alpaca paper
accounts are margin accounts, so they could buy before then by borrowing for a moment, but a
cash account can refuse a buy that needs cash that isn't there yet.
- The runner sends the sells, then checks every 5 seconds until none of them can still fill
  (filled, cancelled, expired or refused), then sends the buys.
- After 2 minutes it halts and alerts, with the buys unsent. Once the sells fill, a retry sends
  the buys: the sells come back as already sent.
- Paper then rehearses what a small live cash account will need.

### No cash buffer (settles ADR 0016's open point)
A buy for a dollar amount spends exactly that amount, so price moves don't change what a buy
needs. With the sells filled first, the only gap left is a sell filling below the price it was
sized at, which leaves the buys a few dollars short. On paper, margin covers that. Before live
(Phase 8), check how Alpaca treats it in a cash account and decide then.

### `ARJUNA_ENV` (Avi)
`.env.example` now sets `ARJUNA_ENV=paper`, so `uv run --env-file .env arjuna run --env paper`
passes the gate. The gate stays strict: an `ARJUNA_ENV` naming another environment refuses.

## Consequences
- `Broker` gains `unfinished(ids)` (orders that may still fill), `untradable(symbols)` and
  `close()`. `SimBroker` fills at once, so its `unfinished` is always empty.
- About 2 requests per order to send and check it, plus one per symbol to check tradability: a
  few dozen a rebalance, far inside Alpaca's limit of about 200 a minute. No automatic retries:
  a failed call halts, and a person or the next schedule retries.
- `pytest -m paper` checks the real account, that every symbol in the universe is fractionable,
  and that an unknown id reads as no fills. It places no orders, because an order would make
  the next run halt on reconciliation. The first real paper submit is the end-to-end check.

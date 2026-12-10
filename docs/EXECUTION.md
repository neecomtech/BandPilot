# Asynchronous Testnet execution — 2026-12-10

This milestone connects strategy decisions to the Testnet order journal and the market-data/account preflight driver in TESTNET_DRIVER.md. Public Testnet market data were observed; signed account/order behavior remains fixture-verified. No real Testnet order lifecycle is claimed. Live mode and production endpoint overrides are rejected.

## Shared strategy and event timing

`Engine.observe` contains the shared completed 1H/4H signal logic; both execution paths call it. `ladder` and `bands` are shared too. Existing paper replay retains its historical intrabar assumptions; regression tests compare all 18 previously recorded synthetic runs exactly on costs, returns, drawdown, exposure, cycles and final position.

The asynchronous interface takes `on_candle(bar, now)` and `on_quote(timestamp, bid, ask, now)` events. It refuses incomplete or discontinuous candles. Explicit historical backfill updates indicators without enqueuing entries or retaining a historical TP decision. Quotes older than five seconds, future quotes, duplicates and missing candle coverage block decisions/submission. A fresh quote can restore quote freshness; a gap requires contiguous backfill. The Testnet driver supplies REST history and timestamped public WebSocket events with server-clock synchronization.

Entry/TP decisions are consumed on a subsequent observable quote, never at a historical close. Loss checks precede entries, adds and profit exits. Crossed ladder levels are considered in order, one intent at a time, with actual fill reconciliation before the next allocation. `step` is rejected for asynchronous sessions to prevent accidental use of the historical fill path.

## Durable outbox and order recovery

Engine state contains a session ID, cycle counter, monotonically increasing order sequence, immutable parameters, quote reservation, order state, applied trade IDs and their original records. This is committed before the dispatcher touches the exchange. Session IDs survive restart and separate new databases even if their candle cursors coincide.

The journal independently persists intent and a stable mode/session/cycle/sequence-derived client ID before submitting. Dispatcher operations serialize under the engine database's `BEGIN IMMEDIATE`; the journal uses a separate database. A crash after journal commit rolls back the engine update. The next pump finds the existing journal ID and queries it instead of submitting. Simultaneous dispatchers sharing an engine database serialize and apply each fill once. A missing order, incomplete fill history, changed trade or regressing state leaves recovery blocked.

An unresolved submission can be queried/canceled while new submissions are disabled. Cancellation results are reconciled with orders and full trade history; an acknowledgement does not size a sell. Trades are fetched from the oldest ID and paginated. Snapshots must contain the full executed quantity, immutable earlier trades, consistent order identity and no duplicate IDs. Engine accounting and its applied IDs commit in the same transaction. Missing third-asset fee valuation makes the entire application atomic and retryable.

The dispatcher holds the engine write lock during bounded network requests for simplicity. Separate engine instances cannot share the same journal for independent active sessions; one engine/dispatcher pair owns one journal. A future high-throughput worker can replace this with leases, but must preserve the same outbox recovery invariant. The Testnet runtime adds OS worker/account ownership locks and a persistent rate gate. Proven pre-transport deferrals have their own DEFERRED state; only that state can retry submission without querying a potentially accepted order.

## Partial fills, exits and budget

Each BUY intent reserves one sixth of the cycle budget. Quote notional is floored to the configured quote increment (eight decimal places by default; current symbol precision in the Testnet driver), after reserving the configured fee bound. No next buy is submitted while an intent is unresolved. Actual commissions are reconciled: base fees reduce inventory; quote fees affect cash; third-asset fees require a per-trade quote conversion. Testnet preflight verifies commission bounds, current filters, funding and account attribution. An actual cost overrun blocks buys rather than inventing a successful cap check.

The first confirmed fill creates position inventory and starts risk monitoring. The ladder remains unavailable until the first order is terminal; its VWAP uses all gross first-order fills. A terminal partial buy consumes its original allocation, leaving unspent funds idle. Further partial add fills are accumulated once and their level is consumed at terminal state. Unusable rounded levels retain a reason. Consumed levels cannot buy again.

Exit requests latch buy blocking. Unsubmitted buys are canceled locally; submitted/unknown buys are canceled and reconciled through the journal. Late fills join inventory before any sell is sized. A partially filled sell retains inventory and remaining cost basis; after the order is terminal, a fresh quote can request the next sell. Five attempts exhaust automatic retries and retain the position with a blocker. Unsellable dust is recorded with attributable quantity/cost before the cycle closes. No cycle closes with an unresolved order. The latch finishes an initiated exit even if prices subsequently change; a loss condition upgrades its reason to loss. Manual exit requires explicit confirmation.

## Submission gates and verification boundary

`Store` and `Journal` persist separate paper/Testnet-simulation/Testnet mode identities. Production URL overrides fail before signing. CLI exposes a no-network `testnet-demo`, read-only `testnet-monitor`, and an explicitly Testnet-only worker requiring --orders for virtual mutations. A Testnet Dispatcher uses the implemented account preflight in addition to its own freshness checks. Operator confirmations and environment credentials are required; live execution has no configuration switch.

Tests cover a connected partial buy → late cancellation fill → loss sell, timeout after acceptance, crash between journal and engine commits, concurrent dispatchers, immutable/repeated fills, partial sells/residuals, bounded recovery, fees and mode gates. Added driver tests cover feed continuity, account preflight, reset epochs and rate policy. The fixture integration completed five cycles and retained a final open position; reported values are simulated. Public Testnet access was observed; actual API credentials, signed responses/order lifecycles, account eligibility and hosting restrictions remain unverified.

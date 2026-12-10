# Testnet market-data and account preflight driver

Checked 2026-12-10. Live execution remains disabled. Paper dashboard and historical replay are unchanged.

## Data and time

Only the fixed Binance Spot Testnet REST origin and stream host are used. Clock offset is estimated from server time at the midpoint of a request; latency over two seconds rejects synchronization. Signed requests require synchronization no older than sixty seconds, refreshed by the worker every thirty seconds. Credentials stay in process memory; status omits balances/baseline, identity and secrets. Private baseline/history remain in ignored SQLite files.

Startup and reconnect invalidate market readiness before fetching hourly history from the durable cursor (initial warmup is at least eighty hours, UTC 4H aligned). Timestamps must be consecutive and close boundaries exact; incomplete candles are refused. The latest complete native 4H OHLC is checked against four hourly candles. Missing Testnet history after a reset blocks warmup rather than switching to production data. Backfill updates indicators without creating historical orders or keeping a historical TP setup. A fresh stream close can create a new decision.

The combined stream subscribes to UTC 1H/4H klines and the 24-hour ticker. Only `x=true` klines are consumed. Ticker `E` supplies exchange time; bookTicker reception time is not used as proof of freshness. Quotes must be no older than five seconds. Hour-boundary delivery has a five-second grace before REST fallback; 4H closing data are verified against native REST data before a fresh 4H decision. WebSocket ping/pong is handled by pinned websocket-client. Disconnects/shutdowns and a scheduled 23-hour rotation require reconnect/backfill with exponential delays. On stop, readiness and connection status are invalidated. No missed-hour execution is synthesized.

## Preflight and attribution

Before a new order, the driver audits known terminal order history and queries current exchangeInfo, signed account permissions/balances, myFilters, commission schedules, open orders and account order-rate counts, plus reference/average prices. It refreshes a timestamped REST ticker quote after account reads; excessive RTT or stale quotes block submission. First TP sells recheck estimated minimum profit at that refreshed quote. Loss conditions override buys/TP. Existing uncertain intents query/cancel by their original identity and do not get resubmitted through this path.

The account UID is hashed for identity/ownership checks. A baseline is established only before attributable history exists. All applied trade records explain base/quote cash movements and commission debits in their actual assets. Converted third-asset fees affect P&L but do not pretend to debit quote cash. Original inventory and recorded residuals are included in account expectations, while sells are capped by active-cycle inventory. Changed identity, unexplained balances or missing known orders halt an epoch; the driver never silently rebaselines.

Permission checks require Spot account trading and supported order types. The operator must separately confirm Testnet access, hosting region and API restrictions, including disabled key withdrawals/IP restrictions. Testnet lacks the production SAPI key-permission inspection workflow; account withdrawal capability is not treated as an API-key permission. Configured fee reservation must cover undiscounted taker plus buyer/seller, special and tax rates. Discounts are not assumed to remain available. Initial free quote must fund the configured cycle budget. Missing checks block new orders, while read-only public monitoring continues.

Filters include tick bounds, common LOT_SIZE/MARKET_LOT_SIZE increments (zero fields handled as disabled), quote precision, min/max quantity, market-applicable notional flags/reference prices, MAX_POSITION, per-order MAX_ASSET and open-order limits. MAX_ASSET constrains order quantity/notional, not total holdings. Fixed ladder levels never move after first-fill anchoring; newly invalid levels are marked unusable. Sells obey maximum market quantity through bounded chunks; below-minimum residuals keep attributable cost. The exchange remains authoritative for moving prices, depth and execution-range rejection. Unknown rules or unsupported account STP requirements block rather than guess. Local unsent size-invalid orders cancel before re-planning; submitted intents remain immutable.

Third-asset fees use the close of the completed one-second conversion candle immediately before each trade, using a direct or inverse Testnet pair. Price/source timestamp are retained per trade. Missing conversion data block accounting until resolved. This is a documented historical valuation convention, not proof of the exchange's fee conversion price.

## Rate limits, ownership and reset recovery

The durable rate budget tracks estimated request weights, exchange weight headers and Retry-After. Setup/account endpoints deliberately reserve 100 weight each; other supported routes reserve five. The local budget is at most half the advertised minute limit, capped at 3,000. One quarter is reserved for sells, reconciliation/cancellation and clock reads. Rate limits still apply to exits; priority does not bypass an exchange cooldown. Account ORDERS counters block mutations until the next server-aligned interval when exhausted.

No HTTP mutation is automatically retried after an uncertain result. A rate refusal that occurs before transport is recorded as DEFERRED, distinguishable from UNKNOWN. Only this proven-unsent case may retry the same intent, after fresh preflight; a crash in the send path still leaves UNKNOWN and requires queries. Backoff survives restart. REST reconciliation continues without fresh market data when possible; new mutations always require current execution checks.

OS locks prevent two workers owning one directory and prevent two order-enabled workers claiming the same Testnet account in this installation. Locks release automatically after a process crash. Engine writes serialize with durable journal updates; bounded network work still holds the engine write transaction, so controls can encounter a busy database. One installation cannot detect another installation except through account/order/balance checks; operator isolation remains required.

A halted epoch requires investigation and explicit reset confirmation. The new-epoch command refuses an active old worker, requires a fresh directory, preserves old history and links a new session to its predecessor. It does not claim the old inventory was sold. Fresh public/account verification is required before the new worker can trade. A missing uncertain first order alone is not proof of reset; do not use reset confirmation to bypass it.

## Verification boundary

Observed without credentials: Testnet server-time sync, exchangeInfo filters, contiguous 1H REST history, native 4H comparison, public WebSocket messages and fresh quotes. These checks created zero orders. Evidence is in data/testnet-public-observation.json.

Simulated: signed-account responses/filters, fee bounds and asset accounting, preflight → buy → loss sell, original inventory isolation, disconnect/gap recovery, conflicts/reset latches, order/rate limits, partial fills, cancellation races, unknown outcomes and epoch replacement. Signed endpoints and order lifecycles have not been exercised on the actual exchange. Read-only/explicit --orders controls and fixed-origin guards are tested. Authenticated user-data ingestion and recovery are now implemented and fixture-tested; financial reconciliation remains authoritative through REST. See USER_STREAM.md.

The Testnet dashboard/status controls and authenticated recovery are implemented. Next, perform and record a small credential-backed Testnet lifecycle once access/settings are confirmed; continue deterministic lifecycle exercises while credentials are unavailable. Live execution requires a separate future implementation and explicit real-money authorization.

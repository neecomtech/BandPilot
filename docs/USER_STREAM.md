# Testnet dashboard and authenticated recovery

Checked 2026-12-10. Live execution disabled; Testnet defaults remain read-only. Actual authenticated exchange behavior is unverified without credentials.

## Authenticated transport

The worker connects only to `wss://ws-api.testnet.binance.vision/ws-api/v3`. It uses HMAC `userDataStream.subscribe.signature`, signing alphabetically sorted API-key/recvWindow/timestamp pairs with the server-side secret. This avoids the Ed25519-only session-logon path. No legacy listen-key lifecycle or URL credential is used. Subscription request IDs must match replies; subscription ID zero is valid. Raw replies, credentials, signatures, balances and subscription requests are never persisted or exposed to the dashboard. Exceptions from the socket library are replaced with fixed recovery reasons.

All account events are subscribed, including external account changes. `executionReport` maps current/original client IDs to bot intents; it cannot create inventory or import an external order. Account-position, balance, lock and order-list events request account checks. Event digests are bounded to 256 entries, independent of connection subscription ID. Out-of-order event timestamps preserve the maximum observed event time but still request recovery. Events received before acknowledgement are ignored; subsequent REST recovery covers that window. A full event backlog blocks readiness until drained.

`session.subscriptions` heartbeats run every thirty seconds and must respond within ten seconds. Missing subscriptions, mismatched subscription IDs, termination/expiry, server shutdown, transport failures and a 23-hour rotation invalidate readiness. New sockets resubscribe and recover before buy permission returns. WebSocket weight counts update the shared rate gate; rate errors honor server-timestamp retryAfter. Reconnect attempts back off and respect persistent cooldowns.

## Recovery and accounting

Events are durable reconciliation hints, not an alternate financial ledger. Recovery queries each affected/outstanding/current-cycle order and its full trades through the existing journal. Snapshot application and applied trade IDs commit atomically in engine state. Only after uncertain orders are resolved does account preflight compare balances against the baseline plus actual-asset ledger. A failed query cannot silently rebaseline or turn an unseen accepted fill into a reset conflict. Missing known terminal orders can halt the epoch. Late fills attributed to a closed/different cycle block rather than being merged into a new cycle.

Once REST and account checks succeed, a connected subscription becomes healthy. A disconnected subscription can enter REST fallback: buys remain blocked, while loss monitoring and risk exits may continue after current REST/account checks. Cancel/query reconciliation does not require stream readiness. An unresolved order, missing fee conversion, balance conflict or cooldown keeps recovery incomplete and blocks new submissions. Read-only workers can reconcile but never submit/cancel exchange orders.

The worker polls public and authenticated sockets on its single SQLite-owning thread. Server-side callbacks never access worker socket objects. Authenticated traffic can be silent; lack of account events is not interpreted as lost connectivity. Heartbeats and periodic REST checks supply liveness checks. A high-volume account or slow REST recovery may delay socket processing; the bounded backlog and freshness checks stop new buys rather than claiming continuity. Authenticated fixture tests do not establish exchange latency or account eligibility.

## Browser boundary and controls

`serve --testnet-directory <worker-directory> --port 8081` binds one existing Testnet session to loopback. `--db` remains the paper-only route and cannot open Testnet state. No request can select a different session, enable Testnet orders or live mode, submit credentials or override strategy settings. The dashboard has read-only configuration, pause/resume and a confirmed manual-exit request. Worker enablement remains the explicit --orders CLI flag plus account/operator gates.

The browser projection includes chart candles/bands, trade markers, cycle inventory/cost, Decimal-calculated metrics, ladder status, recent events, order state summaries and allowlisted feed/preflight/user-stream diagnostics. It excludes private execution state, account baselines/identity, raw fills/messages, credentials and signatures. Average entry uses actual gross buy fill VWAP; break-even uses remaining attributed cost and configured exit-fee bound; marked P&L includes modeled adverse exit slippage and residual marks. Committed capital includes pending buy reservations. Display formatting/chart coordinates use browser numbers, not order calculations.

Each HTTP request uses its own SQLite connection. GETs attach read-only without schema writes, so WAL snapshots remain readable while the worker holds a write transaction. Controls serialize with the worker; a busy transaction returns a retryable error. The threaded localhost server enforces allowed Host/Origin, JSON bodies, bounded requests and a control token; no frames/CORS access is enabled. Browser updates use textContent for event/recovery text. The UI cannot promote a read-only worker into trading mode.

## Verification

Observed: credential-free public Testnet monitoring, live dashboard status/charts, persisted browser pause, disabled read-only resume/exit when no position, and the existing paper dashboard's position/P&L. No exchange orders were created and no credentials used.

Automated: HTTP projection privacy, host/origin/control-token rejection, paper/Testnet isolation, pause/resume restrictions, manual confirmation, WAL reads during a writer, HMAC subscription construction, ID zero, duplicate/out-of-order events, restart/missed-fill reconciliation, query failure/retry without false epoch halt, heartbeat/termination, REST risk fallback, closed-cycle late-fill blocking, rate cooldown and sanitized errors. Actual signing acceptance, subscription lifecycle and real Testnet fills still require credential-backed observation.

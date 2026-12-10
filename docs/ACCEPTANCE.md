# Bounded Testnet acceptance/lifecycle runner

Implemented 2026-12-10. Default mode is isolated simulation; live execution is disabled. The runner never chooses an exchange mode because environment keys happen to exist.

## Execution and provenance

`python -m bandpilot testnet-acceptance` launches a supervised child process with a fresh output directory. Simulation injects a persistent exchange/account/clock fixture and in-memory authenticated socket into the existing Runtime. It exercises the production engine, feed validation, account preflight, journal, Dispatcher, user-stream recovery and a real loopback dashboard HTTP server. No Binance REST/WebSocket transport is created; environment keys are not read. Optional websocket-client is not required by the simulation path. Paper commands and the separate historical backtester are unchanged.

Simulation sessions use testnet-simulation database/journal metadata. Runtime/feed require an explicit simulated client for that mode; a real TestnetClient cannot attach. The temporary dashboard API labels its mode TESTNET SIMULATION and cannot promote it into actual Testnet. The fixture supports configurable USDT reference pairs and uses synthetic price-100 history plus scripted quotes; its settings, date range, fixture version and implementation hash appear in the report. An injected entry decision tests execution, not Bollinger signal selection or alpha.

The reference scenario:

1. Verifies data warmup, signature acknowledgement, REST account agreement and dashboard projection.
2. Pauses/resumes through the dashboard API.
3. Accepts a partially filled buy but deliberately loses the submission response.
4. Restarts Runtime from persisted state, recovers fills without resubmitting, then pauses and cancels the buy while an additional late fill arrives.
5. Confirms the terminal first-fill VWAP anchors the ladder and that a crossed add cannot buy while paused.
6. Reconnects the authenticated socket, replays duplicate/misleading events and proves REST-authoritative inventory is unchanged.
7. Rejects an unconfirmed manual exit, accepts the confirmed request, processes terminal partial sells and records unsellable dust.
8. Reconciles unique commissions, quote cash, realized P&L, remaining residual basis and pre-existing base inventory. Verifies no unresolved orders/cycle remain and the browser excludes private records.

At default settings the fixture has one completed cycle, three unique exchange order intents, one cancellation, two buy fills and two sell fills. Fees are 0.118306 quote, realized net P&L is -1.312206 quote, and residual is 0.001 base with 0.100100 cost and 0.098 scripted mark. Original base holdings remain untouched. These are deterministic engineering evidence, not actual exchange fills or market-return evidence. Small/custom allocations may not exercise every scripted sell path and cannot receive a full lifecycle pass merely by closing everything as dust.

## Bounds and stopping

Defaults are 30 wall seconds, 100 scenario/worker steps, 250 API-attempt units, six unique submitted client IDs and 600 quote of cumulative fee-reserved buy allocations. Wall seconds must be positive and at most 300; order cap is at most twelve. Other bounds are validated before launch. Cycle budget must not exceed the run quote cap. Existing output directories with content are rejected. An OS lock prevents two supervisors owning the same directory.

Each simulated RPC or actual REST/WebSocket API attempt counts before transport. Requests include setup/recovery/audit operations; passive received events, automatic ping/pong and localhost HTTP controls are not exchange API attempts. Bounded steps still cover the latter scenario actions. Before each order submission, the durable budget records a stable client-ID reservation and the fee-inclusive buy amount. Reconciliation never refunds an unknown reservation. Sell intents consume order slots but do not replenish quote capacity; cancellation consumes request budget and is reported separately. Known-unsent rate deferrals retain their original identity/reservation and cannot manufacture new budget. The exchange remains authoritative for actual commissions and fills; preflight verifies the configured fee bound.

The parent terminates the child at the wall deadline even if a network operation is blocked. It waits a bounded time for process termination, then reads committed state without network calls. Interrupting the supervisor also terminates the child. Reports/checkpoints are atomically written when the output filesystem is writable; startup/child failures and partial/unreadable snapshots are reported rather than called clean. Final file inspection/report writing may take a short additional time after the worker deadline. No order mutation is performed after a bound to make a failed run appear complete.

Already accepted exchange orders may still fill after the child stops. `end_state.position` is last reconciled inventory, not a new exchange snapshot. Unknown/open journal outcomes explicitly mark inventory as potentially different; pending reservations and unknown/proven-unsent intent counts are retained. An unresolved position/order sets recovery_required and requests operator investigation. Never discard a retained Testnet session or reuse its directory to hide uncertain exposure. Simulation artifacts must never be opened by a credential-backed Testnet worker. For actual Testnet, inspect the retained session with the existing read-only tools before choosing an explicit recovery action.

## Explicit actual Testnet mode

`--mode testnet --config <file>` is an explicit exchange probe mode. Missing config/credentials are blocked before exchange requests. With keys it can verify public feed, signed account/filter/commission checks, dashboard projection and signature subscription. It remains read-only unless `--testnet-orders` is also present, and cannot report order-lifecycle acceptance as passed without actual buy/sell fills and a closed, reconciled cycle.

`--testnet-orders` explicitly requests a virtual manual lifecycle smoke test: after fresh market/authenticated/account checks, inject one initial entry decision, then pause buys and request confirmed dashboard exit when a fill is observed. It does not change the normal worker's strategy. Config budget/loss/profit/fee settings and operator Testnet/API/hosting confirmations are required; normal fixed-origin, account ownership, filter, balance and recovery gates stay active. At least two order slots are required before testing, and bounds apply to setup, fills and all subsequent recovery. A missing/slow subscription, unsupported signed endpoint, rate cooldown or partial liquidation can make a bounded run incomplete; no success is fabricated.

Actual Testnet mode has not been exercised with credentials in this milestone. Its API/subscription/order acceptance remains unverified. The negative credential-free probe was observed to return blocked with zero exchange attempts. Tests verify gate and supervision behavior. Fixed Testnet endpoints were rechecked against official documentation; production/live endpoints are not accepted.

## Reports and exit status

`report.json` is the structured operator artifact; `REPORT.md` contains an evidence table and financial/bound/end-state summary. `child-result.json` checkpoints preserve checks completed before a forced stop. Budget, session and fixture exchange SQLite files retain recovery evidence; no keys, signatures, account baseline or raw authenticated frames are included in the reports. Account baseline is private session state only.

Statuses are passed, failed, blocked, bounded, timed_out or interrupted. Only passed returns CLI exit code zero; all incomplete/non-passing runs return two. Passed simulation checks are explicitly synthetic; actual exchange behavior remains in unverified. Runtime/checkpoint failure cannot be promoted to a pass by a final empty snapshot. Fees/returns are reported even when negative, and residuals remain on the ledger.

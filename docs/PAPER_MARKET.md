# Continuous market-feed paper trading

Implemented 2026-12-10. Live execution remains unavailable. This session uses public Binance Spot market data and a local simulated account, with no credentials or authenticated stream.

```powershell
python -m pip install -r requirements-testnet.txt
python -m bandpilot paper-market --directory data/my-paper-market --cash 600
python -m bandpilot serve --paper-directory data/my-paper-market --port 8082
```

Run the worker and server in separate terminals, then open http://127.0.0.1:8082. The worker continues when the browser closes. Ctrl+C stops it; run the same command to recover the session. `--seconds 30` provides a short observation; `--once` initializes public history and checks local recovery without waiting for stream quotes. A JSON `--config` uses the existing `strategy` Config schema. Strategy/account settings and starting cash must match on restart; use a fresh directory to change them. Pause persists across restart. Resume and confirmed manual exit use the dashboard, and execute only while the worker has fresh data. Browser settings remain locked for this session.

The original `worker` / `serve --db` commands retain accelerated synthetic replay. Testnet monitor, worker, dashboard and bounded acceptance remain separate.

## Data and local execution

`PublicMarket` permits only GET time, exchangeInfo and klines at the fixed market-data-only REST origin `https://data-api.binance.vision`. WebSocket candles and timestamped tickers use `wss://data-stream.binance.vision`. No environment credentials are read, no private/account endpoint exists in this client, and no exchange order method is implemented. Public HTTP failures feed the persistent conservative rate/backoff policy.

These public origins are documented by [Binance's market-data-only FAQ](https://github.com/binance/binance-spot-api-docs/blob/master/faqs/market_data_only.md), checked 2026-12-10. They supply public production-market observations, while all account activity remains simulated locally.

The shared Feed backfills contiguous closed 1H candles, verifies native 4H agreement, suppresses historical decisions and enforces fresh exchange timestamps. Startup/reconnect requires backfill; gaps, disconnects and stale quotes block new execution. Connections rotate before 24 hours and reconnect with bounded exponential delay. The shared ExecutionEngine consumes closed-candle strategy decisions on subsequent quotes and processes loss exits before additions. Public symbol tick, quantity and minimum-notional settings refresh at startup, every 60 seconds and immediately before new submissions. Failed refreshes retry after five seconds; unavailable/unsupported rules block new submissions. This models local order sizing, not full live account/filter eligibility.

`paper-market` is a persisted mode distinct from paper replay, Testnet simulation and Testnet. Its journal accepts only the local PaperAccount transport. The worker owns an OS lock. Engine, intent journal and account are separate SQLite databases under the session directory. Preserve all of them together.

Starting inventory is zero and starting quote cash is explicit. BUY quantity is rounded down from its fee-reserved tranche using ask plus configured slippage; SELL uses bid minus slippage. Fees are charged in quote currency. Simulated balance and immutable fill records commit together before the engine applies the result. Crash recovery queries the stable local order ID; it does not repeat a debit or fill. Each tick reconciles cash from initial cash and attributed fills, inventory from position plus residuals, and total fees. A mismatch pauses buys and blocks new mutations. Starting cash is never replenished on restart, and insufficient funds retain a blocked intent.

Immediate complete fills remain the default. An optional persisted latency and partial-fill model is available below. Neither model includes order-book depth, spread forecasting or empirical exchange commission/latency calibration. Signal timing is shared with the asynchronous Testnet engine; replay intrabar assumptions are not used. Performance is simulated and does not establish profitability. History remains durable and grows with session duration.

## Acceptance and evidence

```powershell
python -m bandpilot paper-acceptance --directory data/my-paper-acceptance
python -m unittest discover -s tests -v
```

The acceptance command requires a fresh output directory. It uses a finite synthetic feed (400 available hourly bars), no external requests and no credentials. It drives the same PaperRuntime, Feed, dispatcher, durable journal, account and strategy as the continuous command. It writes `report.json` and `REPORT.md`; failed checks return CLI status two. This finite offline scenario is separate from the supervised bounded Testnet acceptance runner, which remains unchanged.

Thirteen checks cover historical suppression, duplicate candles, pause, actual closed-candle entry/fills, restart identity/balances, stale quotes, disconnect blocking, reconnect backfill, missing-hour recovery, completed cycles, cash/inventory/fee reconciliation, tranche budget and absence of unresolved outcomes. Additional tests cover crash after account commit, loss exits, confirmed dashboard exit, insufficient cash, balance tampering, mode isolation and private-route rejection. The offline test forbids external HTTP and Testnet requests even when environment credentials are present.

A short real public-feed observation initialized history, verified 4H aggregation and received timestamped quotes without credentials or orders. Evidence is `data/paper-market-public-observation.json`; this does not claim observed real-market strategy fills. The deterministic acceptance release is `data/paper-acceptance-release/report.json`.


## Latency, partial liquidity and current rules

Copy `config.paper-fills.example.json` to `config.paper-fills.json`, or create a JSON file:

```json
{"latency_ms":1000,"interval_ms":1000,"fraction":".4","timeout_ms":10000}
```

```powershell
python -m bandpilot paper-market --directory data/paper-delayed --fill-model config.paper-fills.json
python -m bandpilot paper-acceptance --extended --directory data/paper-extended-check --hours 480
```

The model accepts a local NEW order without changing balances, waits the simulated latency, then fills at most one slice per eligible fresh quote. Slice quantity is a fraction of the original accepted target, rounded to its accepted quantity increment; the final slice can be smaller. Each slice uses that quote's bid/ask plus configured slippage. A BUY never exceeds its reserved quote notional or available simulated cash. Only actual slices incur fees and change inventory. No historical, stale, duplicate or disconnected quote invents catch-up fills. Timeout ends the unfilled remainder as EXPIRED, preserving earlier fills and cost basis. Pause/exit cancels the remainder; a slice already due on the current fresh quote reconciles before cancellation. Terminal partial buys anchor the fixed ladder from their actual VWAP. Exits wait for attributed buys, then partial sells continue under the shared exit latch/retry bound.

Accepted targets, increments, fill history, next eligibility and expiry are durable in the account database. Restart without `--fill-model` loads the saved model; an explicitly conflicting model is rejected. The no-model default retains immediate fill behavior and can open existing paper sessions. Preserve the account, model, journal and engine together.

Rule refreshes update quantity increments, precision, quantity bounds and modeled notional limits before new local mutations. Unsent invalid intents cancel locally and exits replan from attributed inventory; accepted intents retain their original target/increment and immutable history. Ladder prices stay fixed: invalid waiting levels become unusable with reasons and may recover when compatible rules return. Raised minimums can make new allocations infeasible without preventing inventory/history from loading. Cached last-valid rules support recovery of accepted orders during a rules outage or symbol suspension; new submissions still require a successful current check. Query failures reconcile fills before balance conflicts are diagnosed. Dashboard status includes rule health and the persisted fill model.

The sizing filters follow the [official Binance filter definitions](https://github.com/binance/binance-spot-api-docs/blob/master/filters.md), checked 2026-12-10. Modeled notional uses execution quotes rather than exchange average/reference-price checks; this does not establish actual exchange eligibility.

Extended acceptance defaults to 480 simulated hourly periods (20 days), with four subsequent timestamped quote observations per hour. It first injects an explicitly labeled operational entry to exercise latency/restart/cancellation/rules/dust, then runs the actual closed-candle strategy. It checkpoints JSON checks and writes a final Markdown report with settings/model, source hash, bounds, fees/P&L, retained position/orders/residuals and recovery status. The release report is `data/paper-extended-release-final/REPORT.md` (21 checks). No external request or credentials are used; tests forbid external HTTP even with environment keys populated.

`--hours` accepts 240 through 2000. Extended acceptance also bounds events and checks wall elapsed time (default/max 300 seconds, configurable with `--max-seconds`). These are cooperative limits in a finite offline local scenario, not the separate hard subprocess supervision used by Testnet acceptance. A bound/interruption reports bounded/interrupted, returns nonzero, preserves session state and requests recovery; it never runs cleanup trades after the limit. Existing output directories are rejected. This scenario does not claim observed market execution or profitability.


For longer offline runs with a hard parent deadline and OS memory/CPU protection, use `python -m bandpilot paper-soak --directory data/my-paper-soak`. Defaults cover 720 simulated hours with additional event/submission/history/storage limits. See [supervised soak commands and recovery](PAPER_SOAK.md). Existing `--extended` acceptance retains its cooperative limits.

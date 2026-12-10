# BandPilot

Buy the dip, one level at a time.

[GitHub repository](https://github.com/neecomtech/BandPilot) · [Cross-platform CI](https://github.com/neecomtech/BandPilot/actions/workflows/verifier-ci.yml). Verifier publication is disabled pending an independent release reviewer and configured protections; version 1.0.0 is not yet published.

The [Windows reconnect investigation](docs/WINDOWS_RECONNECT.md) documents the reproduced metadata-sampler/report-sharing race, qualified attribution, bounded diagnostic driver and source-pinned migration for existing lineages.

Single-user Bollinger Band strategy research and paper replay for Binance Spot. Includes a persistent paper dashboard, historical backtests, and a Testnet market-data/account preflight worker. **Live execution is disabled.** Python 3.11+. Paper/replay need no third-party dependencies; Testnet streaming uses the optional package below. Run commands from `D:\BandPilot`.

```powershell
python -m unittest discover -s tests -v
python -m bandpilot backtest
python -m bandpilot historical
python -m bandpilot.results
```

`historical` downloads 2024 BTCUSDT 1H candles from Binance's public-data endpoint once, validates continuity, caches OHLC and SHA256 metadata, then writes `data/historical-report.json`. The final quarter was reserved as holdout before the comparisons. `backtest` writes a clearly labeled synthetic report to `data/backtest.json`. All results are simulated, not exchange fills. See [results](docs/RESULTS.md), [research](docs/RESEARCH.md), and [strategy](docs/STRATEGY.md).

## Paper dashboard

Use two terminals:

```powershell
python -m bandpilot worker --db data/paper.sqlite --interval 1
```

```powershell
python -m bandpilot serve --db data/paper.sqlite --port 8080
```

Open http://127.0.0.1:8080 and select **Start paper session**. Explicit budget and loss threshold are required. One real second advances one synthetic hourly candle. A complete 960-hour fixture takes about 16 minutes; use `--interval .02` for a fast demonstration. Pause stops new buys while risk monitoring continues. Resume preserves the ladder. Manual exit asks for confirmation. Stopping either terminal does not stop the other; close the browser and the worker keeps running. Restart the worker with the same database to restore the exact cursor and active cycle. Fixture completion retains any final open position. Use a new database filename with both commands for a fresh run; no reset button silently deletes history.

This milestone is accelerated fixture replay, not live market paper trading. Pair is configurable for strategy labeling; fixture prices are synthetic for every selected symbol. Defaults for tick/step/minimum notional are fixture assumptions, not current exchange filters. Charts share the engine's stored bands, with 1H/4H selection, zoom and candle hover. The 4H view currently plots completed 4H closes/bands rather than full OHLC candles.

`config.example.json` documents all settings without secrets. UI accepts pair/budget/loss/minimum profit; other settings are available through `Config` in Python and replay code. UTC is used in storage and dashboard. The HTTP server binds only to loopback, rejects cross-origin JSON mutations, and has no remote deployment/authentication support. Do not expose it publicly.

## Testnet integration demo

For a bounded end-to-end acceptance run, use the simulation default:

```powershell
python -m bandpilot testnet-acceptance
```

It creates a fresh directory under `data/acceptance/`, runs the real worker/preflight/journal/stream-recovery and localhost dashboard API against a persistent fixture exchange, and writes `report.json` plus `REPORT.md`. It never reads environment API keys or contacts Binance, even if keys are set. Simulation state is tagged separately from actual Testnet state. Defaults: 30 wall seconds, 100 steps, 250 API-attempt units, 6 unique order intents and a 600-quote fee-inclusive reservation cap. Non-passing results exit with code 2.

```powershell
python -m bandpilot testnet-acceptance --directory data/my-acceptance --max-seconds 30 --max-steps 100 --max-requests 250 --max-orders 6 --max-quote 600
```

Output directories must be fresh; existing histories are never overwritten. The default scenario verifies timeout-after-acceptance, restart/query-before-retry, partial/late cancellation fills, dashboard pause/resume/confirmed exit, stream reconnect/deduplication, partial sells, residuals and fee/balance/P&L assertions. It injects an execution-entry decision and scripted prices; it is not a strategy profitability test. The reference fixture records a small negative result and dust explicitly. A timeout/bound stops the child process, preserves state, and reports unresolved orders/exposure instead of issuing unbounded cleanup trades.

Explicit Testnet probes and virtual manual lifecycle testing are separate opt-ins:

```powershell
python -m bandpilot testnet-acceptance --mode testnet --config config.testnet.json
python -m bandpilot testnet-acceptance --mode testnet --config config.testnet.json --testnet-orders
```

Actual Testnet mode requires an explicit config and server environment credentials. Without credentials it returns **blocked** before any exchange request. Without `--testnet-orders`, signed account/subscription probes can run but order-lifecycle acceptance remains **blocked**, not passed. The order flag explicitly authorizes a bounded **virtual manual buy/exit test**, distinct from waiting for a Bollinger setup: it queues one initial tranche and requests a confirmed dashboard exit as soon as position inventory is observed. Existing operator/preflight gates still apply. There is no live mode. Do not start a manual cycle unless you can supervise retained exposure if a bound stops recovery. See [acceptance details](docs/ACCEPTANCE.md).

```powershell
python -m bandpilot testnet-demo --directory data/testnet-demo
```

This command uses no credentials or network calls. It connects `ExecutionEngine` → persisted order intents → `Dispatcher` → `Journal` → a persistent deterministic exchange simulator. It writes `engine.sqlite`, `journal.sqlite`, `exchange.sqlite` and `report.json` in the selected directory. Repeating with the same directory resumes the durable cursor and reconciles pending orders; use a different directory for a fresh run. The 960-hour synthetic demo completes five cycles and retains its final open position. This is an integration demonstration, not Testnet-observed performance. Its next-open quote sampling differs from the historical runner's intrabar loss/ladder assumptions.

`ExecutionEngine` reuses the paper engine's closed-candle signals, band formula and fixed ladder calculation. Only reconciled trades change inventory. Partial first buys wait for a terminal order before anchoring the ladder to VWAP; terminal partial buys consume that allocation without topping it up. Loss/manual exits latch buy blocking, cancel and reconcile outstanding buys, then size sells from attributed inventory. Terminal partial sells can generate another sell on a fresh quote; after five attempts the engine retains inventory and exposes a recovery blocker. Below-minimum residuals retain cost basis and markable quantity. Third-asset commissions require an explicit quote conversion for each trade ID before accounting is committed.

The paper dashboard/worker commands still open paper databases only. Asynchronous sessions use `testnet-simulation` or `testnet` database metadata, and journal databases are separate from engine databases. Cross-mode reuse is rejected, including opening a journal as engine state. Existing paper databases migrate to explicit paper metadata without changing their strategy state.

## Testnet monitoring and worker

Install the optional transport, then check public Testnet data without credentials:

```powershell
python -m pip install -r requirements-testnet.txt
python -m bandpilot testnet-monitor --once
python -m bandpilot testnet-monitor --seconds 30
```

`--once` uses REST only; a continuous monitor uses Testnet WebSocket 1H/4H closed candles and timestamped ticker quotes. It synchronizes server time, backfills contiguous hourly candles, derives 4H bands and cross-checks the latest native 4H candle. Disconnects invalidate readiness and require REST recovery. Startup/recovery candles cannot place historical trades. Public REST and WebSocket access were observed on 2026-12-10; account permission and order behavior remain simulated because credentials were unavailable. A stopped monitor reports its feed inactive. No production-data fallback is used.

Use a separate directory for a Testnet worker and explicit strategy settings:

```powershell
python -m bandpilot testnet-worker --config config.testnet.example.json --directory data/my-testnet --once
python -m bandpilot testnet-worker --config config.testnet.example.json --directory data/my-testnet
python -m bandpilot testnet-status --directory data/my-testnet
```

These commands default to **read-only**. The worker reads `BANDPILOT_TESTNET_KEY` and `BANDPILOT_TESTNET_SECRET` from its server environment when present; without them it continues public monitoring and reports account checks blocked. Do not paste credentials into chat, source, config files or browser fields. The example configuration contains no secrets. It requires explicit budget/loss settings and leaves operator confirmations unset. Actual order mutation requires a separately edited configuration confirming Testnet access, API restrictions and hosting region, plus the explicit flag:

```powershell
python -m bandpilot testnet-worker --config config.testnet.json --directory data/my-testnet --orders
```

`--orders` enables **virtual Binance Spot Testnet orders only**, and only after fresh feed, symbol/account filters, commission bounds, attributed balances and operator checks pass. `--once` never opens new orders. Confirm Spot API permission, disabled key withdrawals and IP restrictions at the Testnet/account interface; `account.canWithdraw` is an account capability, not proof of the key's withdrawal permission. Keep one order-enabled worker per Testnet account. OS locks prevent overlapping workers in the same directory and across directories for the same account in this installation. No live endpoint or live mode is accepted.

Controls persist through worker restarts:

```powershell
python -m bandpilot testnet-control --directory data/my-testnet pause
python -m bandpilot testnet-control --directory data/my-testnet resume
python -m bandpilot testnet-control --directory data/my-testnet exit --confirm
```

Pause cancels buys while an order-enabled worker continues risk monitoring; exit requires confirmation. Read-only workers never submit/cancel orders, so queued exit/cancellation work requires an order-enabled worker. Network reconciliation holds a bounded SQLite write transaction, so a control command may need retrying if that transaction is busy.

## Testnet dashboard

Attach a dedicated localhost dashboard to the same Testnet worker directory:

```powershell
python -m bandpilot serve --testnet-directory data/my-testnet --port 8081
```

Open http://127.0.0.1:8081. It shows current market data/charts, ladder, reconciled inventory/fees, reserved capital, account preflight, authenticated stream/recovery, epoch blockers and order states. Pause/resume and confirmed manual exit persist to that worker's database. Resume is disabled for a read-only worker or halted epoch. Exit is a request, executed only by an active order-enabled worker after cancellation/reconciliation and fresh execution checks. Browser controls cannot enable orders, change settings, switch databases or enter credentials. The existing `serve --db data/paper.sqlite` command remains paper-only.

The API explicitly projects browser-safe fields; it never returns the account baseline/identity, raw authenticated frames, signatures or internal order records. Metrics use server Decimal arithmetic. Host/origin checks and a per-server control token protect mutations; browser updates use the token automatically. Status reads use a read-only WAL connection and remain available during a worker write. No remote hosting or multi-user authentication is provided.

## Authenticated stream recovery

With environment credentials, the continuous worker automatically uses the fixed Testnet WebSocket API `userDataStream.subscribe.signature` method with HMAC signing. Credentials/signatures stay server-side. Without credentials, it does not attempt an authenticated connection; public monitoring and the dashboard remain available.

Execution reports and account/balance events trigger REST/journal reconciliation rather than directly changing inventory. Subscription acknowledgements, identity checks, periodic subscription heartbeats, reconnect backoff, rotation and termination events are handled. A reconnect must reconcile order/trade history before account balances are compared; this avoids treating a missed accepted fill as an external transfer. Duplicates/out-of-order events cannot apply fills twice. New buys require a connected, reconciled stream. During a stream outage, risk monitoring continues and exits can use REST after recovery succeeds; pending cancellation/query recovery remains available. Contradictory late fills belonging to a closed/different cycle block for attributed-inventory recovery.

Authenticated subscription, heartbeat and reconnection behavior are fixture-verified. No actual authenticated Binance session or order lifecycle has been observed without credentials. See [stream/dashboard design](docs/USER_STREAM.md).

## Account and reset recovery

The account baseline is established once before trading; original inventory is never assigned to a bot cycle. Actual trade quantities, exchange quote amounts and commission assets explain balance changes. Unexplained transfers/trading, changed identity or disappearance of a known order halt the account epoch. Unknown submissions stay blocked and reconcile by their original client ID; no timeout causes a blind retry. Pre-transport rate deferrals are separately recorded and can retry safely because no HTTP request was made. Weight/order limits and server Retry-After are honored, with request capacity reserved for exits/recovery.

After investigating a genuine Testnet reset, stop the old worker, preserve its history, explicitly halt it if necessary, and create a new epoch in a fresh directory:

```powershell
python -m bandpilot testnet-control --directory data/my-testnet halt --confirm
python -m bandpilot testnet-new-epoch --directory data/my-testnet --new-directory data/my-testnet-after-reset --config config.testnet.json --confirm-reset
```

Never use reset recovery to hide an uncertain submission or a balance conflict. The old inventory/ledger remains in the old directory; the new directory starts read-only with a new session and establishes a fresh account baseline on startup. Credentials are not copied or persisted. See [feed/preflight details](docs/TESTNET_DRIVER.md) and [execution design](docs/EXECUTION.md). Signed account/filter queries and a complete actual Testnet order lifecycle still need credential-backed verification.

## Safety and accounting limits

The existing paper replay uses atomic quote-fee fills. The asynchronous driver has connected fixture tests for preflight, actual-fill accounting, cancellation, timeouts, crashes and reset detection. A credential-backed exchange lifecycle has not been observed. Hourly intrabar loss-first assumptions can be pessimistic; detailed trade data is needed to resolve path and liquidity uncertainty. Buy-and-hold is fully invested from the first open, while the bot waits through indicator warmup and invests in tranches. No deposits, funding, leverage, tax or yield are modeled in backtests. Residual inventory remains on the ledger with cost and mark value; it is not discarded.

Real-money placement requires explicit user authorization after account eligibility, hosting region, permissions and recovery checks. Nigeria access and intended hosting region remain account-level blockers for exchange activation; public data connectivity does not establish permission to trade.


## Continuous public-market paper session

Use a simulated account with current public market data, without credentials:

```powershell
python -m bandpilot paper-market --directory data/my-paper-market --cash 600
python -m bandpilot serve --paper-directory data/my-paper-market --port 8082
```

Run these in separate terminals. The worker uses the shared asynchronous strategy, public-only REST/WebSocket feed, durable local orders and simulated cash/inventory. Dashboard pause/resume and confirmed exit persist. Restart with the same directory/settings/cash; balances are not reset. Live execution stays disabled. Existing fixture replay and Testnet commands remain separate.

Run offline acceptance with `python -m bandpilot paper-acceptance --directory data/my-paper-acceptance`. No credentials or external requests are used. See [continuous paper design and commands](docs/PAPER_MARKET.md) and [verified acceptance report](data/paper-acceptance-release/REPORT.md). Immediate fills remain the default; `--fill-model <JSON>` adds persisted simulated latency/partial liquidity. `paper-acceptance --extended --hours 480 --directory data/my-extended-paper` exercises 20 simulated days, recovery and current symbol-rule refresh offline. Market profitability and real liquidity/latency remain unverified.

The extended release passed 21 offline checks over 480 simulated hours. See [extended paper acceptance](data/paper-extended-release-final/REPORT.md).


## Supervised offline paper soak

```powershell
python -m bandpilot paper-soak --directory data/my-paper-soak
```

Defaults simulate 720 hours in a separate process with hard wall/OS memory/CPU protection and event, local-order, storage, history and state-size limits. No credentials or external network are used. Limits stop the run while preserving partial inventory/orders and read-only recovery reports; histories are not pruned. Live trading remains disabled. See [limits and recovery](docs/PAPER_SOAK.md) and the [release report](data/paper-soak-release-final/REPORT.md).


Durable offline soak recovery uses `paper-soak --directory <same-directory> --resume`. Clock/cursor, original source/model and cumulative budget usage are retained. Raising a ceiling requires `--resume --extend-budget --max-events <new-total>` (or other explicit total); it never resets prior consumption. Each attempt keeps its own report. See [resume and lineage semantics](docs/PAPER_SOAK.md).


## Soak integrity and migration

Use `paper-soak-inspect --directory <lineage>` for frozen read-only inspection. The registered `paper-soak-migrate --source <durable-v1> --destination <fresh-directory>` adapter creates a durable-v2 copy with original artifacts retained under `origin/`, sealed control history and inherited budgets. It neither trades nor resets usage; unknown versions are refused. See [supported transition, integrity checks and limits](docs/SOAK_MIGRATIONS.md).


## Portable soak lineages

`paper-soak-export --directory <lineage> --output <new.zip>` creates a verified data-only bundle and SHA256 sidecar. `paper-soak-verify --archive <bundle> --expected-sha256 <digest>` verifies it offline; add `--restore-directory <fresh-directory>` to restore without trading or resetting budgets. Known prior v2 builds have separate audited adapters for plain and already-migrated lineages, preserving the audit/receipt chain. See [commands, contracts and bounds](docs/SOAK_PORTABLE.md).

The [versioned trusted verifier and release process](docs/TRUSTED_VERIFIER.md) packages an isolated, dependency-free verify/restore launcher. CI covers full Windows/Linux suites and Windows/Linux/macOS consumers on Python 3.11–3.14; hosted results require running the workflows. Local builds are marked as development builds. Releases require tagged source, matrix success, reproducible artifact equality and authenticated GitHub provenance. Live trading stays disabled.

For repository activation, `python -m tools.prepare_github --output data/github-activation-handoff --rehearse` prepares an allowlisted source handoff and tests clean tagged Git builds plus byte-preserving recheckout without credentials or remote writes. Follow the [activation runbook](docs/GITHUB_ACTIVATION.md) for the remaining operator steps.

The [Ubuntu verifier-fixture investigation](docs/UBUNTU_VERIFIER_FIXTURE.md) records native exit-accounting evidence, bounded fail-closed resampling and exact-source lineage migration. Verifier 1.0.0 remains unpublished.

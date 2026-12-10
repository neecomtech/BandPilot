# Hard-supervised continuous-paper soak

Implemented 2026-12-10. This command uses only the synthetic public-feed fixture and local simulated account. It reads no credentials, strips credentials from the child environment, blocks network calls and additional subprocesses in the worker, and has no live/Testnet mode.

```powershell
python -m bandpilot paper-soak --directory data/my-paper-soak
```

Defaults replay 720 hourly periods (30 simulated days) with the persisted 1,000-ms latency, 40% fill slices, 1,000-ms slice interval and 10,000-ms expiry model. The existing extended operational checks run first, followed by the actual shared closed-candle strategy. These are accelerated synthetic observations, not 30 days of wall time or observed exchange fills. Existing `paper-market`, `paper-acceptance --extended`, replay and Testnet commands remain separate.

The parent starts one child, attaches its OS guard and then releases a startup barrier. It monitors independently of the worker's progress, so a blocked request, database operation or noncooperative loop cannot defeat the wall deadline. Worker stdout/stderr/stdin are discarded instead of growing logs or filling pipes. A per-lineage OS lock prevents concurrent owners. Fresh runs require an empty output directory; explicit resume validates the retained source and state. On Windows the child window stays hidden.

## Limits

| CLI option | Default | Enforcement |
|---|---:|---|
| `--hours` | 720 | Finite fixture; accepts 240–20,000 |
| `--max-seconds` | 300 | Parent wall deadline; includes launch/setup |
| `--max-cpu-seconds` | 240 | OS CPU limit plus parent total-CPU sampling |
| `--max-memory-mb` | 256 | OS memory allocation/address-space limit |
| `--max-disk-mb` | 128 | Workload directory sampled every 100 ms; separate SQLite main-file page limits |
| `--max-events` | 10,000 | Checked before each delivered feed frame, including duplicate frames |
| `--max-orders` | 200 | Checked before each unique local submission, across worker restarts; zero is valid |
| `--max-history` | 5,000 | Maximum count among series, hourly/four-hour closes, events, trades and cycles, sampled every 20 frames |
| `--max-state-mb` | 16 | Serialized engine-state size, sampled every 20 frames; also bounds parent snapshot reads |

MB options use MiB (1,048,576 bytes). Wall/CPU bounds must be finite and positive, at most 86,400 seconds. Memory accepts 64–4,096 MiB; disk 1–4,096 MiB; state 1–128 MiB. Other numeric ranges are validated before the output directory or worker is created. Increasing hours alone does not increase resource budgets.

Windows uses a Job Object with a job-wide committed-memory cap, user CPU-time cap, one active process, and kill-on-job-close. The parent additionally monitors total user+kernel CPU every 100 ms. Native OS CPU accounting has its own granularity; this is not a claim of exact sub-millisecond CPU termination. Closing the supervisor's job handle kills its worker. The implementation follows [Microsoft's job limit definitions](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_limit_information) and [extended memory limits](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_extended_limit_information).

Linux uses `RLIMIT_AS`, rounded-up whole-second `RLIMIT_CPU`, no core dumps, a 64-descriptor ceiling and a parent-death kill signal. The child runs in its own process group for termination. Linux enforcement is implemented but has not been observed on this Windows installation. See [Python resource limits](https://docs.python.org/3/library/resource.html). Other platforms fail closed rather than silently running without hard protection. Failure to install or monitor the guard stops the worker and reports failure.

Disk/history/state thresholds are sampled stops and can overshoot between observations. They are not filesystem-wide hard quotas or history pruning. Each main SQLite database is also restricted to approximately one sixth of the disk budget, with WAL autocheckpointing and journal size guidance; WAL totals are still sampled separately. All durable trade, inventory and fee history is preserved. The report/control files live outside the workload storage budget so a stopped run can still produce a report. The user must provide writable space for reporting.

## Reports, stopping and recovery

The output contains:

- `report.json` and `REPORT.md`: parent-owned outcome, limits/enforcement, sampled/terminal usage, completed checks, source hashes and final read-only snapshot.
- `resources.json`: atomic worker resource checkpoints, including the resource that stopped progress.
- `workload/report.json` and `workload/REPORT.md`: underlying extended scenario assertions and synthetic financials, when available.
- `workload/session/`: engine, journal, account/model and lock files. Preserve all databases and WAL files together.

Only a clean zero-exit child with passed assertions and a reconciled final snapshot can return `passed`/CLI zero. Other statuses are `resource_limited`, `timed_out`, `interrupted` or `failed`, with CLI exit code two. Native allocation failures, CPU termination and SQLite page-cap failures cannot be promoted to a pass. The parent reserves no cleanup order capacity and never instantiates a trading worker while reading the retained state.

After a hard stop, the snapshot reads committed SQLite WAL data with query-only connections. It reports attributed position/cost, outstanding intents/reservations, authoritative local account balances, residual quantity/cost, fees/P&L and any mismatch between account and engine. A missing/partial/corrupt/oversized session is reported as unknown with recovery required. A process's last committed `active` flag may be stale after forced termination; `worker_stopped` is the supervisor's observed process outcome. Final snapshot/report work can take a short additional time after the worker's deadline.

Resource use is checkpointed/sampled; after a forced stop some usage is the last observation, not a fresh worker measurement. A completed run uses final event/submission counts and incorporates the final state/history size. OS memory values refer to Windows committed memory or Linux virtual address space, not comparable RSS measurements. Reports keep that backend distinction explicit.

No fills, cancellations, exits, balances or fees are fabricated to make a stopped run look complete. Pending simulated orders and exposure remain for investigation. New runs require fresh output. Versioned durable runs can now be resumed explicitly as described below; no automatic restart or source guessing occurs. Do not connect a retained historical fixture session to another feed or open it as Testnet state.

## Verification

```powershell
python -m bandpilot paper-soak --directory data/soak-small --hours 240
python -m bandpilot paper-soak --directory data/soak-stop --max-events 2
python -m unittest discover -s tests -v
```

The event-limited example intentionally returns nonzero and retains a reconciled partial buy plus its pending remainder. Tests also stop a sleeping noncooperative process at the parent deadline, reject a 128-MiB allocation under a 64-MiB OS cap, terminate a busy CPU loop, verify parent CPU monitoring, stop at zero submissions, history/state/disk limits, preserve unknown partial snapshots, handle launch/guard/interruption failures and complete a supervised lifecycle. Environment credentials are excluded from the launched child.

Final 720-hour evidence: `data/paper-soak-release-final/report.json` and `REPORT.md`. Public feed connectivity was observed in earlier milestones; this soak makes no new public-network or real-order claim. No live trading is enabled.


## Durable offline resume and budget lineage

```powershell
python -m bandpilot paper-soak --directory data/my-resumable-soak --hours 720 --max-events 2
python -m bandpilot paper-soak --directory data/my-resumable-soak --resume
python -m bandpilot paper-soak --directory data/my-resumable-soak --resume --extend-budget --max-events 10000
```

The first command intentionally stops with a partial buy. The second keeps the same exhausted two-event ceiling, so it does not advance the fixture clock or replenish events. The third explicitly raises the **cumulative** event ceiling and continues the same session. Non-passing launches return CLI two; a completed, reconciled run returns zero. Unspecified resume limits load from the saved lineage rather than from new-command defaults.

Each new durable lineage contains `soak.sqlite`, which persists:

- A versioned synthetic-source identity, source-module/data hashes, original strategy, fill model and fixed total-hour horizon.
- Exact fixture index, millisecond clock, rule state and logical feed availability; the next scenario action and exact prepared frame are written before execution.
- Scenario cursor, completed checks, capture values, engine session identity and cumulative reserved feed-event count.
- Budget revisions and launches with parent-attempt links, reserved/charged wall and CPU usage, and event counts before/after.

The durable action protocol runs the same labeled operational sequence and then the shared closed-candle strategy. Before a feed delivery, it reserves one event and persists its frame and target clock. If a hard stop occurs between the engine/account/journal commits and the scenario cursor commit, resume replays that **same** prepared frame at the **same** simulated time under its original reservation. Duplicate quote/candle handling, stable journal identities and immutable fill records reconcile it without a second debit, fill slice or event charge. Accepted orders are queried before new submission. The pending completed-candle decision is preserved atomically during offline close/reopen; recovery does not backfill over an unconsumed signal. Wall downtime does not move the synthetic clock or expire an order.

Clock, rule state, frame, cursor, event count and completed check names are reconstructed from the immutable source plan and validated before continuation. The engine's stored session/candle cursor and quote time must match the checkpoint. Source/model/data changes, corrupt budget/cursor state, a different engine, a concurrent owner or a legacy directory without `soak.sqlite` are refused. Old pre-durable soak reports cannot reveal the exact interrupted instruction, so there is no automatic migration or guessed resume. The registered v1-to-v2 copy adapter is now available; see [integrity and versioned migration](SOAK_MIGRATIONS.md). Other source changes still require a separately audited adapter; keep old artifacts intact.

`--max-seconds` and `--max-cpu-seconds` are cumulative lineage ceilings. A launch receives only the unspent remainder, still protected by the OS job/process guard and hard parent deadline. Event reservations are never refunded after a crash. Local order limits count the existing account's unique accepted orders across every launch; deferred unsent intents keep their original identity. Memory, disk, history and state settings remain resource ceilings over the same retained state.

Any raised ceiling requires both `--resume --extend-budget`; reductions and changes to the original hour horizon are rejected. The explicit extension appends a revision; it never rewrites earlier usage or gives the lineage a fresh starting balance. For example, `--resume --extend-budget --max-seconds 600 --max-cpu-seconds 480` grants cumulative totals of 600/480, not another full allowance on every restart.

If a supervisor disappears before final accounting, its entire reserved wall/CPU remainder is conservatively charged and the launch is marked `abandoned`. This can require an explicit budget extension even if the worker ran briefly. The runner does not invent a refund based on an unverified partial report. Failed starts and normal stops record available observed accounting. At most 1,000 launches are accepted in one lineage. Parent identity validation/report I/O is outside the worker's wall/CPU measurement; source/data sizes and launch count are independently bounded.

Normal finalization preserves an immutable `attempts/0001/report.json` and `REPORT.md` (then `0002`, etc.), plus its resource checkpoint and previous workload checkpoint when available. A vanished supervisor may leave no final report; recovery preserves an `abandoned.json` audit record with its full charged allowance and last durable cursor/clock/pending action. Root `report.json` shows the latest outcome with cumulative lineage charges, revision history, cursor, exact clock and pending action. Markdown provides the outcome, limits, accounting snapshot and checks; the full budget lineage is in JSON and SQLite. Engine/journal/account/model databases remain under the same `workload/session`; no position is copied into a fresh account. Completed-lineage resume performs a read-only financial verification without starting a worker or advancing the clock. Reports/control metadata may receive a new verification-attempt record.

Recovery tests force a process exit after a local partial fill commits but before engine application, and after a closed candle commits its entry decision but before scenario advancement. Resumed results match equivalent uninterrupted runs. Tests also cover cap exhaustion without clock/balance rewind, explicit extensions, zero-order deferral recovery, abandoned-launch charges, source/engine/cursor rejection, concurrent ownership and initialization interrupted by a hard deadline.

Current release evidence is `data/paper-soak-resume-release-final/attempts/` and `report.json`. Previous soak release artifacts retain their original pre-durable source hashes and remain historical evidence. All execution is local simulation; live trading stays unavailable and no credentials or external requests are needed.


The current release preserves four attempts: a two-event partial-fill stop, a same-budget retry with no clock/cash movement, explicit event-ceiling extension and completion, then completed-lineage CLI verification with no worker. All 21 checks passed over 720 simulated hours; six cycles and the retained 0.09920-base residual reconcile. The final run charged 122.922 cumulative wall seconds and 38.109375 worker CPU seconds within the original ceilings. All 16 stored module hashes match the release source.


New lineages now use durable v2 with transactional row checksums and an append-only control audit chain. Known durable-v1 releases must use `paper-soak-migrate` into a fresh directory before resuming under this runner. The adapter preserves the original archive, clock/cursor, fill model, budgets and launch ancestry. `paper-soak-inspect` verifies copied snapshots without trading. See [migration tooling](SOAK_MIGRATIONS.md).
# Linux worker-exit resource observation

Linux can remove `VmPeak` from a terminating worker's `/proc/<pid>/status` before its process entry disappears. The sampler accepts missing memory data only when `/proc/<pid>/stat` reports terminal state Z/X/x, retains the final CPU ticks and leaves the supervisor's previous maximum memory sample intact. Missing accounting for a live worker still fails closed. OS memory/CPU/parent-death guards and all cumulative budgets are unchanged. Existing portable-v2 lineages require the explicitly pinned copy migration described in SOAK_PORTABLE.md before resume under this source build.


# Windows reconnect investigation

Verifier 1.0.0 remains unpublished; the publication workflow stays disabled. All runs here are offline simulations. No trading credentials, live orders or Testnet requests are used.

## Evidence and attribution limit

The original Windows/Python 3.11 job in run 48621556628 retained a failed workload with worker exit 2, four reserved events, cursor 14, no pending action, disconnected feed and a 0.531-second worker duration. Five checks had committed, including `disconnect`. The underlying child error and temporary files were removed by the original test teardown. They cannot be recovered from that log. Later CI retains failed checkpoints and includes the child report in assertion output.

This places the failure after the disconnect check commits and before backfill's pending record commits. Checkpoint report publication is in that window. It does not establish the missing exception type.

The supervisor's original `disk_usage` used `Path.stat()` on every workload file while the worker atomically replaced reports. [CPython 3.11.9's Windows stat implementation](https://github.com/python/cpython/blob/v3.11.9/Modules/posixmodule.c#L1771) opens an attribute handle with sharing mode zero. Concurrent stock sampling/report replacement reproduced Windows access-denied errors without injecting a filesystem fault. A CPython 3.14 control also reproduced the race; this is not claimed unique to Python 3.11.

This confirms a self-induced sampling/publication race consistent with the retained failure, rather than proving the unavailable original exception. A separate controlled native sharing denial reproduces the precise retained checkpoint signature. These evidence classes remain distinct.

## Correction and compatibility

The sampled disk observer now uses cached `DirEntry.stat()` metadata for ordinary Windows files. Traversal and accounting remain sampled; the disk ceiling, per-database page caps and OS wall/CPU/memory guards are unchanged. Disappearing files remain tolerated, while access errors propagate. No broad permission-error retry or exception suppression was added. External sharing denials still stop safely and require explicit recovery.

The exact previous post-Linux-fix 23-file source has a registered `durable-v2-windows-disk-sampling-preserve-state` copy adapter. Only `paper_soak.py` and the adapter catalog change among those frozen files. The exact reviewed paper-soak target hash joins the existing process-limit target hash; target drift and unknown source builds reject. Prior registered sources inherit both explicitly pinned observation fixes, with the fixture-plan contract and stable trading modules unchanged. Existing originals, migration receipts/audit ancestry, clock/cursor and charged budgets are preserved. Old supported sources can verify, but need explicit migration into a fresh copy before resume.

## Bounded diagnostic driver

```text
python -m tools.windows_reconnect --output data/reconnect-stock --iterations 20 --max-seconds 180
python -m tools.windows_reconnect --stat-race --output data/reconnect-io --race-seconds 5
python -m tools.windows_reconnect --full --fault-checkpoint --output data/reconnect-fault --iterations 1 --max-seconds 600
```

All destinations must be fresh. Sessions/reports are retained on both pass and failure. Each stock trial runs the original supervisor/worker from an event-2 partial order to event 4, crossing disconnect/backfill/cancellation, with existing cumulative budgets and hard worker guards. Trials are independent fresh lineages; no existing lineage's usage is reset. Iterations, pre-start wall reservations and total sampled investigation storage are bounded. A run stopped by its investigation reservation returns nonzero, not a zero-trial pass.

The IO probe has no account and runs a guarded sampler concurrently with the unmodified atomic report writer. The controlled-fault profile is explicitly marked instrumented/diagnostic: it opens one native non-sharing handle at the post-disconnect report boundary, records the resulting exception, releases it and resumes the same lineage within the existing budgets. The full variant compares all financial outputs with an uninterrupted baseline and verifies completion without a new worker. This is fault injection, not evidence of a spontaneous historical failure.

The local reproduction runtime is official embedded CPython 3.11.9 / SQLite 3.45.1, with valid Python Software Foundation signatures checked before execution. Its embedded isolation flags differ from the installed CI interpreter; they are recorded rather than treated as identical environments. The manually dispatched `windows-reconnect.yml` workflow runs the same probes on an installed Windows 2025/Python 3.11 runner. It has read-only permissions, bounded duration and attempt-versioned diagnostic artifacts. It never publishes a verifier release.

Local evidence is under `data/windows-reconnect-investigation/`, including the original failure report, runtime signatures/hashes, before/after race results, retained stock trials and controlled-fault recovery sessions. Exact results and hosted run links are recorded in PROGRESS.md.

## Observed result

The focused installed Windows 3.11 [diagnostic run](https://github.com/neecomtech/BandPilot/actions/runs/48635846641) passed with zero errors across 9,426 concurrent writes, 20 stock trials and a full native-denial/recovery equivalence profile. The subsequent [21-job matrix](https://github.com/neecomtech/BandPilot/actions/runs/48636989686) passed 168 tests on each of eight suite hosts/versions and all 96 bundle verification/restoration checks. The original exception remains unavailable; the reproduced sampler race is corrected, with failure capture retained for other causes. Verifier publication remains disabled.

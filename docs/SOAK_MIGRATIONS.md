# Durable soak integrity and versioned migration

Implemented 2026-12-10. All tools operate on local simulated-paper artifacts. They do not read credentials, connect to the exchange, instantiate a trading worker, submit/cancel orders or advance the fixture clock. Live trading remains disabled.

```powershell
python -m bandpilot paper-soak-inspect --directory data/old-soak
python -m bandpilot paper-soak-migrate --source data/old-soak --destination data/migrated-soak
python -m bandpilot paper-soak-inspect --directory data/migrated-soak
python -m bandpilot paper-soak --directory data/migrated-soak --resume
```

The destination must not exist and must be separate from, and not nested inside, the source. Migration is an explicit copy operation; it never upgrades the original directory in place. Resume is a separate command and still obeys all cumulative ceilings. An exhausted lineage still needs an explicit `--extend-budget`; migration grants no allowance and resets no cash, events, orders, clock, strategy or model.

## Supported transition

The first registered adapter is `durable-v1-to-v2-preserve-state`. It accepts the exact 16-module durable-v1 source fingerprint pinned from the previous release in `bandpilot/migrations/durable-v1-baseline.json`. It upgrades control metadata and integrity records while preserving fixture-plan and financial semantics. It does not permit arbitrary execution changes. Unknown versions/source fingerprints are blocked; there is no force/bypass option and no execution of code from the old artifact directory.

New lineages use durable v2. V2 control changes atomically update a row checksum and append a hash-chained audit entry in the same SQLite transaction. Manifest, progress/pending frame and launch/budget records are covered. Every normal recovery verifies the chain and current source identity. Migrated recovery also verifies the receipt, original archive and inherited budget/progress floors. A checksum-consistent but refunded inherited charge is rejected. These are local consistency checks, not signatures or authentication against someone who can rewrite all artifacts and checksums.

V1 lineages with known source, a valid registered engine and a completed or partial cycle are supported. A committed account fill not yet applied by the engine is supported when the journal and pending action explain it. No fill is applied during inspection/migration. A v1 orphan before any database/session creation can retain its conservative reserved charge. Unregistered partial initialization databases, pre-durable runs without an exact checkpoint, unknown schemas and changed strategy/model/data require a separate adapter; this tool does not guess their history. Two pinned prior-v2 implementation adapters are now supplied for plain and already-migrated v2 lineages; see SOAK_PORTABLE.md. Arbitrary engine/plan changes still need a separate audit.

## What inspection proves

The inspector acquires the lineage and session ownership locks, copies a bounded frozen snapshot, checks source hashes before/after copying and opens SQLite only in that working snapshot. Source SQLite files are never opened by the inspector or migration implementation, so WAL shared-memory reader bookkeeping cannot change original artifacts. `worker.lock` coordination files are excluded from artifact inventories; original data/report/file bytes are preserved. Filesystem inode, access-time and ACL identity are not the evidence being certified.

Checks include:

- SQLite integrity, paper-only namespaces, bounded reads and supported schema/source identity.
- Fixture data, exact clock/index/rules, scenario cursor/check history, prepared frame and event reservation consistency.
- Budget revision membership/monotonicity, contiguous launch ancestry, finite charges and each launch's remaining allowance. Conservative reserved charges for abandoned/running launches are retained.
- Original engine session, strategy, model, starting cash and asset identity; no new account seed.
- Accepted parameters and stable outbox/journal identity, immutable fill indexes and unique trade IDs.
- Full account cash/inventory/commission arithmetic, attributed engine inventory/fees/cost/realized-P&L conservation, and explained unapplied fills.
- V2 row checksums and audit chain. Migrated receipts anchor parent identity, original file inventory, inherited limits/revisions/usage, source hashes and target identity.

An integrity result may be `passed` with `recovery_required: true` when a partial position/order or an explained committed-but-unapplied fill remains. This means the retained state is internally consistent, not that the lifecycle finished. `resume_compatible: false` with a named adapter identifies an intact old version that requires migration. Unknown source versions return `blocked`; corrupt/inconsistent state or an active owner returns a non-passing result. The inspection CLI returns zero only for `passed`, otherwise two. No invalid inspection is promoted to an empty clean state.

## Preservation and activation

Migration works in a unique sibling `destination.partial-...` staging directory. It preserves all original artifact files under `origin/`, including SQLite main/WAL/shared-memory files, reports, earlier attempt evidence and existing temporary artifacts. Byte hashes are inventoried. A separate working copy is normalized through SQLite backup so committed WAL data is included. The immutable origin copy is never opened with SQLite.

The adapter checks source semantics, updates only the working manifest/protocol/source identity, initializes v2 seals/audit, and writes `migration.json`. Before activation it repeats semantic/accounting inspection, compares original and migrated progress/launch digests, budgets, clock, cursor and balances, verifies the preserved archive, and confirms the source bytes still match. The validated staging directory is renamed to the fresh destination. Errors/interruption retain marked staging evidence and do not activate the requested destination or overwrite the source.

Output includes:

- `origin/`: untouched byte snapshot of the source artifacts, excluding ownership locks.
- `migration.json`: checksum-linked adapter receipt, original inventory and inherited budget/progress floors.
- `MIGRATION_REPORT.json` / `MIGRATION_REPORT.md`: before/after integrity evidence and preservation result.
- Working `soak.sqlite`, `workload/session/` and original attempt reports, preserving engine session and lineage ID. Later launches append new attempts rather than rewriting old reports.

The original directory remains intact. Use the migrated copy for continuation; do not run both copies independently. Budget ancestry is preserved within each lineage, not globally enforced against independent filesystem copies or older binaries.

## Bounds and evidence

`--max-artifact-mb` defaults to 512 MiB and accepts 1–8,192 MiB. Inventories stream directory entries and permit at most 20,000 paths (files and directories); linked files/directories are rejected. Reads stream file hashes; control JSON and engine payload sizes are bounded. SQLite inspection and each backup have a 30-second progress deadline. Migration needs space for preserved and working copies plus backup staging; the input bound is not a filesystem quota. A migrated directory includes both copies, so a larger inspection bound may be needed for large inputs.

The pinned prior 720-hour release was migrated to `data/paper-soak-migration-verified`. Its original artifact bytes, 3,636 reserved events, fixture clock/cursor, account balances, prior reports and cumulative budget charges remained unchanged. The v2 copy passed inspection and completed-lineage resume without a worker. See `MIGRATION_REPORT.json`, `release-verification.json` and the original directory `data/paper-soak-resume-release-final`.

Tests cover partial-order continuation, committed unapplied fills, abandoned allowance inheritance, WAL snapshots, original byte preservation, direct row/audit/balance/receipt/archive corruption, inherited refunds despite valid new seals, unknown adapters/namespaces, active ownership, bounds and interrupted staging. These are offline simulation and integrity observations; they establish neither real exchange behavior nor market profitability.


See [audited v2 adapters and portable export/verification](SOAK_PORTABLE.md) for audit-prefix-preserving v2 upgrades and bounded data-only bundles.

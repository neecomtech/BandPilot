# Audited durable-v2 adapters and portable lineage bundles

Implemented 2026-12-10. This is offline paper-data tooling. Export, verification, restoration and migration do not submit orders, advance the fixture clock or read exchange credentials. Live trading remains disabled.

## Audited v2 adapters

```powershell
python -m bandpilot paper-soak-inspect --directory data/old-v2
python -m bandpilot paper-soak-migrate --source data/old-v2 --destination data/upgraded-v2
```

Two adapters are pinned to the prior 20-entry durable-v2 build in `bandpilot/migrations/durable-v2-baseline.json`:

| Adapter | Source | Preservation contract |
|---|---|---|
| `durable-v2-control-audit-preserve-state` | Known v2 without a migration receipt | Append the new manifest identity to the existing audit chain; retain progress, accounting and launch/budget rows. |
| `durable-v2-migration-chain-preserve-state` | Known v2 with prior migration ancestry | Also preserve the old receipt and complete parent archive in a new `migration-origins/<id>/` snapshot; keep the earlier working archive. |

These are explicitly reviewed implementation/metadata upgrades. They do not authorize arbitrary changes to strategy or execution. The fixture-plan function has a pinned contract hash, and existing trading, data, storage, locking and supervision modules outside the audited metadata change list must still match the source fingerprints. An unreviewed engine or plan change blocks the adapter even when the old source fingerprint is recognized. There is no force option or execution of archived code.

The existing pinned v1-to-v2 adapter remains available. All copy migrations preserve lineage/engine IDs, source/model, prepared event/time, budget revisions and consumed/reserved usage. V2 upgrades append one manifest audit entry instead of rebuilding or resetting the audit chain. The receipt anchors the inherited audit sequence/head, and future inspection/resume checks that prefix as well as inherited budget/progress floors.

Existing `origin/` and `migration.json` files are preserved inside the new parent snapshot rather than overwritten as ancestry. `migration.json` records the current `archive_relative` path; old receipts without that field retain the `origin/` convention. Unknown source builds still need a separately reviewed adapter.

## Export, verify and restore

```powershell
python -m bandpilot paper-soak-export --directory data/my-lineage --output data/my-lineage.zip
python -m bandpilot paper-soak-verify --archive data/my-lineage.zip --expected-sha256 <64-hex-package-digest>
python -m bandpilot paper-soak-verify --archive data/my-lineage.zip --expected-sha256 <64-hex-package-digest> --restore-directory data/restored-lineage
```

Export requires a new output file outside the source directory. The adjacent `.sha256` file contains the package digest. A verified frozen snapshot is exported, round-trip verified, then published; the original artifact inventory must remain unchanged. Ownership lock files are not packaged. Reports, committed SQLite main/WAL/shared-memory files, nested origin archives, migration receipts and budget/audit history are included as data.

The ZIP contains `bundle.json` and `artifacts/<relative path>` files. The versioned manifest has every artifact's byte size and SHA256, an inventory digest, checksum-linked semantic facts and the manifest's own checksum. Semantic facts include lineage/engine identity, clock/cursor, event reservations, budget charges, account balances, pending recovery state, control/audit digests and completion status. No runnable verifier, old adapter code, keys or account transport is embedded. Semantic verification requires a trusted installed BandPilot build with matching source or an explicitly registered adapter.

Verification checks the optional external package digest, manifest and all file hashes, then independently inspects extracted data in an isolated temporary snapshot. It compares reconstructed financial/budget/clock facts against the manifest. Self-contained checksums establish consistency, not sender authenticity: obtain the expected package SHA256 through a trusted channel if provenance matters. Nothing from the archive is executed.

Verification alone creates no lineage or launch and places no trades. With `--restore-directory`, a verified byte copy is staged and activated only into a fresh directory. New ownership markers and an ancillary `.portable-imports/<id>.json` receipt are added; original artifact bytes and database records are retained. Restoration does not migrate, extend budget, reseed cash or resume automatically. An intact old-v2 bundle can verify successfully with `resume_compatible: false`; explicitly migrate its restored directory before continuation. A current compatible lineage can use normal explicit `paper-soak --resume` afterwards.

## Bounds and failure behavior

- `--max-artifact-mb` defaults to 512 MiB and accepts 1–8,192 MiB. It bounds expanded artifact bytes; compressed input is also capped. Migration archives can make a lineage larger than its active databases, so choose an appropriate explicit bound.
- Member names are relative NFC UTF-8, at most 1,024 encoded bytes. Traversal, absolute/drive/backslash paths, Windows device/invalid names, links, directories, encrypted members and case-ambiguous duplicates are rejected.
- ZIP/ZIP64 central-directory counts and size are checked before the ZIP parser builds its member list. At most 20,001 members and 32 MiB of central-directory/manifest metadata are accepted. Only stored or deflated members are supported.
- File sizes are checked before extraction and during streamed decompression. Extraction has a 60-second progress deadline; existing SQL inspection deadlines and lineage row/path budgets also apply. These are bounded data operations, not a new hard-process verification sandbox.
- Extra/missing members, wrong hashes/CRC, unknown bundle versions, semantic drift, unsupported source builds and unsafe or existing destinations never activate a restored directory. Interrupted staging remains marked `portable-in-progress.json`, which recovery refuses.

Successful verification returns CLI zero; failed or blocked verification returns two. Invalid export/migration arguments fail before publication. Failed export staging may remain as a `.partial-...` archive for inspection. A transfer needs space for temporary raw/inspection copies; the byte limit is not a filesystem quota.

Copying a lineage preserves its budget ancestry, not global exclusivity across independent offline copies. Choose one copy for continuation when it represents the same experiment. Keep historical artifacts intact.

## Evidence

The prior migrated 720-hour v2 release was upgraded with `durable-v2-migration-chain-preserve-state`, exported, verified against its external SHA256 and restored to a different path. Completed-lineage resume started no worker and left cash, inventory, fees, clock, cursor and consumed budgets unchanged. The original source bytes stayed unchanged and the old audit prefix/receipt/archive remained verifiable.

Release artifacts:

- `data/paper-soak-v2-portable-release/`: upgraded lineage and migration proof.
- `data/paper-soak-lineage-release.zip` and `.sha256`: portable data bundle.
- `data/paper-soak-portable-release-restored/`: verified restored lineage.
- `data/v2-portable-release-final-verification.json`: migration, export, restoration and read-only continuation evidence.

Tests cover both adapters, refusal of unreviewed execution changes, audit/receipt/archive ancestry, exact artifact round trips, budget preservation, Unicode/path relocation, external hash and data/manifest corruption, hostile ZIP/ZIP64 metadata, links/duplicates/traversal/device names, expanded-size limits and interrupted restoration. Windows behavior was observed; Linux portability/OS-limit CI remains unobserved on this host. Financial figures remain synthetic and do not establish profitability.
# Linux exit-sampling transition

The subsequent `durable-v2-windows-disk-sampling-preserve-state` adapter accepts the exact post-Linux-fix 23-file source. It adds the reviewed cached-directory disk observer and retains the same artifact/account/clock/cursor/budget ancestry. The current catalog pins both runtime targets (process limits and paper soak); all registered historical adapters inherit those specifically reviewed observation fixes. Unknown source builds or target drift still reject. See [Windows investigation and attribution limits](WINDOWS_RECONNECT.md).

The `durable-v2-linux-exit-sampling-preserve-state` adapter accepts the exact prior 23-file portable-v2 implementation. It creates a separate copy, retains original archives/audit/budget ancestry and rebinds source identity to the reviewed Linux exit-sampling correction. Prior receipts are archived using the existing ancestry-preserving path. Original lineages are never changed in place; verification of supported old sources remains available, while resumption requires explicit migration.

The runtime exception is pinned to the exact reviewed `process_limits.py` target SHA256 in `audited_runtime_target_sha256`. It is not a general permission to change supervision code: any target drift rejects adapter selection, and all other stable modules plus the fixture-plan contract retain their existing checks. Only terminal `/proc` resource observation and adapter metadata changed; accounting, strategy, clock, cursor, reserved events and charged budgets are preserved.


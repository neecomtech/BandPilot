# Verifier 1.0.0 independent-review handoff

Prepared 2026-12-10. **Review pending; publication blocked; live trading disabled.** No reviewer approval is implied by this handoff. The owner has not yet identified an independent release reviewer. This document is a review request, not authorization to publish.

## Candidate and evidence

Repository: [neecomtech/BandPilot](https://github.com/neecomtech/BandPilot). Review the exact tested source **`acf934ba1e36a10243a3abae55005f96f468df72`**. Later handoff/documentation commits are outside that tested revision. A future release must select its full reviewed commit explicitly and rerun the exact-tag gates; do not silently substitute current main.

The offline verifier supports verify/restore only, on CPython 3.11–3.14. It must not execute bundle code, trade, migrate, resume a worker or extend budgets. Restoration preserves data and does not authorize resumption. General application hard-soak execution is supported on Windows/Linux; macOS coverage is verifier-only.

| Evidence | Exact result and scope |
| --- | --- |
| [Final CI 48643365336](https://github.com/neecomtech/BandPilot/actions/runs/48643365336) | Candidate above; all 21 jobs passed. Eight suites, 1,352 tests, zero failures/errors/skips; twelve consumers each verified/restored eight producer bundles (96 results). All 29 downloaded artifacts audited, including identical per-producer digest/accounting facts across consumers and 23 source fingerprints. |
| Final CI distribution | SHA256 `96b31c22e3fb6a9625cce99a88733dc44f4a2b81dba7b26eb2ce0664577147bb`. Unreleased CI artifact, without publisher attestation. Its hash is an evidence identifier, not publisher authentication. |
| [Windows focused 48635846641](https://github.com/neecomtech/BandPilot/actions/runs/48635846641) | Earlier source `9d81eef0486933ef339c2d60f0acf6ecff54071b`: 9,426 concurrent writes without errors, 20 stock reconnect trials and controlled native-denial/recovery financial equivalence. Review source differences before applying this evidence to the final candidate. |
| [Linux pre-fix 48642389903](https://github.com/neecomtech/BandPilot/actions/runs/48642389903) | Earlier source `b2dfe17e338a2e69c10668963d57b996852115b1`: 150 stock fixtures passed; first short-worker exit reproduced missing VmPeak with state R and guard RuntimeError, followed by intended unforced exit code 2. Expected diagnostic failure, not a green acceptance gate. |
| [Linux post-fix 48643371936](https://github.com/neecomtech/BandPilot/actions/runs/48643371936) | Final candidate; 150 stock fixtures and 300 short-worker exits passed, no captured sampler errors. Final matrix Ubuntu 3.13 also passed on the original kernel family 7.0.0-1020-azure. |
| Local tests and migration | 169 tests passed. Exact-source copy migration preserved all 541 original artifacts plus account, clock/cursor, event counts, charged wall/CPU, progress and launch digests. All results use simulated accounts. |

Detailed interpretation: [Windows investigation](WINDOWS_RECONNECT.md), [Ubuntu investigation](UBUNTU_VERIFIER_FIXTURE.md), [verifier trust contract](TRUSTED_VERIFIER.md), [migration contract](SOAK_MIGRATIONS.md), [portable format](SOAK_PORTABLE.md), and [release operator runbook](GITHUB_ACTIVATION.md).

## Known limits requiring a reviewer decision

The original Windows reconnect failure (48621556628) and Ubuntu fixture failure (48635793607) lost their child exceptions during temporary-fixture cleanup. Retained original artifacts contain suite summaries, not the missing worker reports. Neither original cause is uniquely recovered. The reproduced Windows metadata/publication race and Linux exit-accounting race are confirmed defects; controlled Windows fault injection reproducing the archived boundary is not a spontaneous reproduction of that historical failure. Green subsequent trials cannot prove absence of other intermittent causes. Reviewer must explicitly accept this residual uncertainty or request further investigation.

Windows correction uses cached DirEntry metadata for ordinary files to avoid exclusive attribute-handle interference with atomic replacement. Persistent access errors remain fatal; sampled disk ceilings are not hard filesystem quotas. Linux correction resamples missing-memory/nonterminal observations at most ten times with nine requested 1ms sleeps. It requires valid memory or an observed terminal state; persistent missing/malformed data still fails closed. Scheduler delays can exceed requested sleep duration. Hard worker limits and parent-death handling remain separate enforcement mechanisms.

Historical adapter support requires complete exact source maps, pinned runtime targets and unchanged plan/stable-module contracts. Old lineages require explicit migration into fresh copies before resume; accepting an unknown build or resetting inherited consumption is outside scope. Preserve byte-sensitive source line endings. Verify that these observation corrections do not alter strategy, fixture, account or budget semantics.

## Review procedure

1. Obtain the candidate independently with trusted Git/Python. Check the full commit, inspect source and workflows before running any supplied code. The local packet contains `candidate-source-acf934b.zip` for convenience; compare its content with Git. The packet manifest/sidecar detects corruption only and is not signed provenance.
2. Read `bandpilot/verifier_release.py`, `bandpilot/trusted_verifier.py` and the bootstrap template under `verifier/`, `bandpilot/soak_portable.py`, integrity/seal/adapter/migration modules, their tests and release workflows. Check ZIP path/link/size bounds, integrity-before-import, isolated `-I -S` execution, narrow capabilities, fail-closed guards, immutable output/version handling and byte-preserving source pins. Review dependency/action pins and workflow permissions independently; CI success is not a code/security review.
3. Review `process_limits.py`, `paper_soak.py`, the exact adapter catalog and sampling tests against the prior source revisions in the investigations. Inspect original failure records, native exception locals, before/after observations and controlled-fault markings. Compare migration proof before/after values and origin preservation. Record remaining concerns rather than marking unavailable evidence as recovered.
4. Reconcile `matrix-evidence-check.json` with all suite/producer/consumer files and distribution metadata in the packet. Match the candidate commit and ZIP digest above, 23 source pins, eight unique producers and twelve consumers. The included local audit script can be inspected and run from a checkout; assertions are review aids, not independent trust roots.
5. If executing checks, use a disposable checkout at the candidate commit with outputs outside the checkout. Run `python -m tools.ci_gate suite --evidence <fresh-output>/suite.json`; expect 169 tests and no skips. Build with `python -m bandpilot.verifier_release build --output <fresh-output>/dist --revision acf934ba1e36a10243a3abae55005f96f468df72 --version 1.0.0` from an exact clean Git checkout, then compare ZIP bytes with the pinned CI artifact. No credentials are needed. Inspect build/check commands in TRUSTED_VERIFIER.md first. Native diagnostic workflows remain bounded and credential-free; redispatch only if the review calls for it.

## Preserved packet

Local destination: `data/independent-review-1.0.0/`. `review-packet.zip` contains this handoff, source archive, investigation documents, allowlisted retained diagnostic evidence, final matrix artifacts, local audit scripts and the read-only remote-state snapshot. `MANIFEST.json` enumerates payload sizes/SHA256; `review-packet.zip.sha256` pins the assembled packet. The packet excludes credentials, CLI authentication storage and downloaded Python installers. Diagnostic fixture files are synthetic. Preserve original evidence; do not rewrite a packet in place after review begins. Packet creation is preparation only: it has not been sent to a reviewer or published as a release.

GitHub diagnostic artifacts have finite retention (14 days for focused probes); preserve the local packet and obtain an independent authenticated copy before relying on them later. Public run links establish navigation, not permanent evidence availability. Local summaries are assertions to reconcile with raw evidence.

## Approval record — to be completed by the independent reviewer

Record in the reviewer's own authenticated review, linked to the exact commit:

- Reviewer identity, review date and independence from author/release initiator.
- Full reviewed source commit and candidate ZIP digest; packet digest used.
- Scope inspected, checks actually rerun, outputs/run URLs and findings.
- Explicit disposition of both unrecovered historical exceptions and observation/limit caveats.
- Adapter/account/clock/budget ancestry assessment and any required changes.
- Decision: request changes / accept source candidate for release preparation; unresolved conditions.

Leave this record pending until an actual independent reviewer provides it. Source review acceptance does not approve environment deployment or publication.

## Remaining release gates — do not execute as part of this handoff

Read-only observation on preparation date: release workflow `disabled_manually`, zero repository tags/releases, no configured environments and no repository rulesets. These are blockers, not completed protections. Verify again before any future release attempt.

An operator must obtain the independent reviewer identity/access; configure `verifier-release` required reviewers with prevention of self-review, exact tag-only `verifier-v*` deployment policy and reviewed admin-bypass controls; configure active immutable release-tag rules with restricted creation and reviewed bypasses; and protect default-branch/workflow changes. The preflight checks environment settings but does not independently validate tag ruleset permissions or reviewer independence. Inspect both explicitly.

Only after independent review, protections and a separate publication authorization may the operator re-enable the workflow and create an immutable exact reviewed tag. Follow GITHUB_ACTIVATION.md: run the complete matrix at that tag, obtain independent environment approval, recheck protections, rebuild clean tagged source, require exact equality with the newly tested ZIP, attest with OIDC and publish once. A new revision changes build metadata and may change the ZIP digest; this candidate digest cannot replace the future exact-tag gate. Authenticate repository/workflow/tag/full commit/attestation before consumer execution. Never replace existing tags/assets, waive review or claim CI artifact provenance as release provenance.

No tag, environment change, workflow enablement, reviewer notification, release, publisher attestation, Testnet order or live-trading enablement is authorized or performed by this handoff.

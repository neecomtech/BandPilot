# Ubuntu Python 3.13 verifier-fixture investigation

Verifier 1.0.0 remains unpublished and live trading remains disabled.

The original run 48635793607 failed `test_distribution_verifies_and_restores_partial_lineage`: the two-event fixture returned `failed` instead of `resource_limited`. The retained artifact contains only suite.json (168 tests, one failure); cleanup removed the worker report. The original exception cannot be recovered or attributed conclusively.

## Native evidence

Read-only diagnostic run [48642389903](https://github.com/neecomtech/BandPilot/actions/runs/48642389903), commit b2dfe17e338a2e69c10668963d57b996852115b1, ran Ubuntu / CPython 3.13.18 / SQLite 3.45.1. All 150 stock two-event fixtures passed. Its first independently bounded short-worker exit trial reproduced `RuntimeError: Live worker memory accounting unavailable` in the unchanged production sampler. Exception-frame locals captured absent VmPeak and state R; an immediate second native read still showed R without memory fields. The worker subsequently exited normally with its intended code 2 without a forced kill. This establishes a real exit-observation defect, not recovery of the original fixture exception. The native probe host used kernel 7.0.0-1018-aws; the original failed suite reported 7.0.0-1020-azure.

## Correction and compatibility

When memory fields are absent and the process is nonterminal, the guard now resamples at most ten times, with nine 1ms sleeps. Only valid memory accounting or an actually observed Z/X/x terminal state succeeds. Persistent missing accounting, malformed data and other access errors still fail closed. Terminal CPU ticks are retained and the supervisor keeps its previous peak memory sample. Hard OS limits and parent-death enforcement remain active; no account, fixture plan or budget row changes. Sleep scheduling can exceed its requested duration; the retry count is bounded, not a new hard wall-time guarantee.

The exact previous 23-file source is registered as `durable-v2-linux-exit-transition-preserve-state`, and the reviewed runtime target hash is pinned. Unknown builds still reject. Old lineages need explicit copy migration before resume; original artifacts and budget ancestry remain intact. Local evidence under data/ubuntu-verifier-investigation includes the original artifact, native-first diagnostics, saved pre-fix source fingerprints and migration-proof.json. The completed Windows-sampling lineage was copied into data/paper-soak-linux-transition-migration without changing its account, clock/cursor, charges, progress or launch digest.

## Reproduction

The manually dispatched ubuntu-verifier.yml workflow has read-only permissions, a 20-minute job timeout and retained attempt-versioned artifacts. It runs:

```powershell
python -m tools.ubuntu_verifier_probe --mode fixture --iterations 150 --max-seconds 600 --output .ci-evidence/ubuntu-probe/fixture
python -m tools.ubuntu_verifier_probe --mode exit --iterations 300 --max-seconds 300 --output .ci-evidence/ubuntu-probe/exit
```

The exit workload is diagnostic-only, with hard memory/CPU/parent-death guards and a two-second parent deadline. No credentials, real trading or publication are involved. Probe instrumentation records original exception-frame locals after a failure and reraises; it does not override production guard decisions.

Post-fix focused run [48643371936](https://github.com/neecomtech/BandPilot/actions/runs/48643371936), source acf934b, passed 150 stock fixtures and 300 short-worker exits with no sampler errors. Downloaded native-fixed artifacts were checked for exact trial counts and empty native_errors.

The final [full matrix 48643365336](https://github.com/neecomtech/BandPilot/actions/runs/48643365336) passed all 21 jobs: 1,352 tests with zero failures/errors/skips and 96 bundle verification/restoration results. All 29 downloaded artifacts passed local audit, including 23 current source pins and identical per-producer facts/digests across twelve consumers. Ubuntu Python 3.13 passed on kernel 7.0.0-1020-azure as well. The unreleased CI ZIP SHA256 is `96b31c22e3fb6a9625cce99a88733dc44f4a2b81dba7b26eb2ce0664577147bb`. See local matrix-evidence-check.json and matrix-artifacts/.

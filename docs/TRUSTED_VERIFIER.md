# Trusted portable-lineage verifier

Verifier version **1.0.0** supports CPython 3.11–3.14 using only the standard library. Its entry point supports offline bundle verification and fresh-directory restoration. It cannot launch a soak, migrate a lineage, extend budgets or submit orders. Live trading remains disabled. Restoring preserves account state, clock, cursor, original artifacts and cumulative budget ancestry; it does not authorize resumption.

## Establish trust before execution

A bundle contains untrusted data. Obtain the verifier separately from a trusted release. A SHA256 sidecar downloaded alongside an archive detects corruption but does not authenticate its publisher. Authenticate the release ZIP's GitHub attestation, repository, release workflow, source tag and full commit **before extracting or executing any release code**. Pin an independently reviewed source commit and use a trusted Python installation and GitHub CLI.

Example, substituting the reviewed repository and full source commit:

```text
gh attestation verify bandpilot-verifier-1.0.0.zip --repo OWNER/REPO --signer-workflow OWNER/REPO/.github/workflows/verifier-release.yml --source-ref refs/tags/verifier-v1.0.0 --source-digest FULL_COMMIT_SHA --deny-self-hosted-runners
```

GitHub documents [artifact attestations](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations); the CLI documents [verification and identity constraints](https://cli.github.com/manual/gh_attestation_verify). Preserve `provenance.intoto.jsonl` with the release for verification using `--bundle`; offline verification additionally needs previously authenticated trust roots. Do not treat the bundle itself as a trust root. Attestation availability depends on the repository's GitHub plan; publication fails if attestation cannot be produced.

After authentication, compare the ZIP SHA256 with the authenticated subject and extract into a fresh directory. Run the installed launcher from any working directory:

```text
python -I -S /path/to/verifier/verify.py --self-check
python -I -S /path/to/verifier/verify.py --archive /path/to/lineage.zip --expected-sha256 EXTERNALLY_PINNED_BUNDLE_DIGEST --restore-directory /fresh/lineage
```

`--expected-sha256-file` accepts a digest sidecar as an alternative. Authenticate the lineage digest separately when provenance of that data matters. Without an expected bundle digest, verification establishes internal consistency only. Never run code delivered inside a lineage bundle.

The launcher requires isolated Python with site initialization disabled (`-I -S`), validates its embedded manifest digest and every payload size/hash before importing BandPilot, and rejects extra/missing files and linked payloads. The whole release ZIP, including the bootstrap itself, is authenticated externally. Runtime network, trading-runtime and subprocess entry points are blocked. These restrictions are defense in depth, not an operating-system sandbox against a compromised Python installation or authenticated malicious publisher. Keep the installed directory read-only and separate from untrusted writers.

## Reproducible builds and versions

```text
python -m bandpilot.verifier_release build --output dist
python -m bandpilot.verifier_release check --archive dist/bandpilot-verifier-1.0.0.zip --expected-sha256 RELEASE_DIGEST
```

Local builds have `development: true` and no source revision. They are useful for review and tests but have no release provenance. An official build also supplies `--revision FULL_COMMIT_SHA --version 1.0.0`; the builder requires an exact clean Git checkout, including no untracked files. No credentials are required to build or verify locally.

`verifier/VERSION` is the release version. Increment the patch for fixes, minor for compatible capabilities/adapters and major for incompatible verifier contracts. Never replace an existing version/tag/assets. Version changes do not grant compatibility to unknown lineage sources. Engine/plan changes still require specifically audited migration adapters.

The deterministic ZIP uses sorted stored entries, fixed timestamps and explicit permissions. It carries the 23 frozen lineage source/config files, package initializer, narrow verifier entry point, manifest, version, instructions and bootstrap; it excludes the general application CLI and release builder. `.gitattributes` preserves exact source bytes, including existing mixed line endings, because source fingerprints are byte-sensitive. Do not normalize those frozen files as housekeeping.

## CI and release gates

`.github/workflows/verifier-ci.yml` configures:

| Role | Hosts | Python | Evidence |
| --- | --- | --- | --- |
| Full suite and bundle producers | Windows 2025, Ubuntu 24.04 | 3.11–3.14 | All tests without skips; native hard limits; partial inventory bundle per host/version |
| Shipped verifier consumers | Above plus macOS 15 Intel (`macos-15-intel`) | 3.11–3.14 | Verify and restore all eight producer bundles with the same distribution |

macOS is verifier-only: hard supervised soak execution remains unsupported there. Consumer checks preserve source hashes, semantic accounting and inherited budget facts through UTF-8 paths and fresh-directory restoration. Jobs upload host/Python/SQLite versions, results and artifact digests. Actions are pinned to reviewed commit SHAs. No Testnet credentials or external market feeds are needed. The macOS architecture is explicitly pinned: initial public CI passed on ARM64/Python 3.14, but GitHub cancelled three other ARM jobs before execution because runners could not be acquired. The maintained gate uses the documented standard Intel image and retains all Python versions and producer checks; see [GitHub's runner specifications](https://docs.github.com/en/actions/reference/runners/github-hosted-runners). Hosted results and their exact source commits are recorded in PROGRESS.md; local checks alone do not establish hosted coverage.

To publish after review:

Use the [GitHub activation handoff and offline rehearsal](GITHUB_ACTIVATION.md) for the source inventory, required regression fixture, real-repository bootstrap and exact operator commands. The release workflow now fails closed on invalid tag/version dispatch and missing reviewer/self-review/tag-deployment protections, and rechecks those protections after environment approval. Remote configuration still requires repository administration.

1. Commit all reviewed code, version and attributes; configure protected release tags and the GitHub `verifier-release` environment with required reviewers. These repository protections require administrator setup; YAML alone does not configure them.
2. Create immutable `verifier-vX.Y.Z` at that clean commit. Dispatch `verifier-release.yml` on that tag with matching `version` input.
3. The workflow runs the entire reusable CI matrix. Publication waits for every producer and consumer job, then rebuilds the exact tagged source and requires byte equality with the tested distribution.
4. After the configured environment approval, GitHub OIDC attests the ZIP; publication includes ZIP, SHA256, build metadata and provenance bundle. Permissions for writing releases/attestations exist only in that publication job. Existing releases are not clobbered. A failed publish may leave an attestation or partial release; inspect it rather than overwriting assets automatically.
5. Independently verify the published identity/digest using the command above before distributing it to operators.

This implementation does not publish a release, create a repository/tag, configure remote protections or claim observed hosted CI. The local candidate is explicitly a development build. Signed Testnet execution remains a separate credential/operator task; live trading stays disabled.

The [verifier 1.0.0 independent-review handoff](INDEPENDENT_REVIEW_1.0.0.md) pins the completed CI candidate, retained investigation evidence, attribution limits and pending reviewer/release gates. Review and publication remain pending.

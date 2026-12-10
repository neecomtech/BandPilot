# GitHub activation and verifier 1.0.0 handoff

The public repository is now [neecomtech/BandPilot](https://github.com/neecomtech/BandPilot), with CI enabled. The real publisher checkout is `D:/BandPilot/data/github-activation-handoff/source/`; the original `D:/BandPilot` workspace remains separate. Portable GitHub CLI is available at `D:/BandPilot/data/github-tools/2.106.1/unpacked/bin/gh.exe`, authenticated as neecomtech using the system keyring. Preserve that tools directory while Git's credential helper references it. No trading credentials were uploaded. Publication is manually disabled pending an independent release reviewer; no publisher attestation exists. See PROGRESS.md for exact hosted results and source commits. Live trading remains disabled.

The preparation/bootstrap commands below document the original handoff and are for a fresh setup. Do not initialize or recreate the existing repository, overwrite a tag or push rehearsal repositories when continuing the activated project.

## Prepared source and offline rehearsal

```text
python -m tools.prepare_github --output data/github-activation-handoff --rehearse
```

The destination must be fresh. `source/` contains only reviewed source/config examples, docs, workflows and tests, plus the `data/backtest.json` fixture required by the regression suite. Generated lineages, local databases, downloaded validation tools, installed verifier copies, credentials files and prior release archives are excluded. The file allowlist is enforced; newly added file types require review. `handoff.json` records each original source SHA256 and proposed version/tag. This is an inventory, not a substitute for reviewing source for accidentally embedded secrets.

`rehearsal/` and `recheckout/` are disposable local Git repositories. The first has a clearly labeled local rehearsal author and `rehearsal/verifier-v1.0.0` tag. The second checks out that tag with `core.autocrlf=true`. Both must remain clean and produce identical clean-revision ZIPs; all 23 frozen lineage files must preserve their original bytes. These commits/tags are **not publisher provenance** and must not be pushed. The builder's `development=false` flag only establishes a clean local Git revision; authentication comes from the later independently verified GitHub release attestation.

Rehearsal commands receive only required operating-system/path/locale variables. Credentials, inherited `GIT_*` overrides and Python import overrides are excluded; system/global Git configuration is disabled and local hooks are disabled. The original workspace is neither initialized nor committed by this helper.

Use only `source/` to initialize the real repository after review. Do not upload the handoff parent directory, either rehearsal repository, generated evidence or the entire existing `data/` tree. The top-level ignore policy excludes all `data/` artifacts except the explicit regression fixture. Original local artifacts are preserved.

## Activate the reviewed repository

An operator must choose the owner/repository, visibility and actual commit author. No destination or identity is guessed. From the prepared `source/`, with Git and GitHub CLI installed and authenticated:

```text
git init --initial-branch=main
git add --all
git diff --cached --stat
git -c core.whitespace=cr-at-eol,-blank-at-eof diff --cached --check
git status --short
```

Review the staged inventory against `handoff.json`. Ensure `data/backtest.json` is staged and no other `data/` files are present. Inspect the examples and source for actual secrets; no credentials belong in this repository. Commit with the operator's real configured Git identity, create/select the intended GitHub repository, and add its reviewed URL as `origin`. Push `main` explicitly; never push rehearsal tags or use a blanket `--mirror`/`--tags` push.

The whitespace check explicitly accommodates the existing byte-sensitive CRLF files and historical blank EOF lines. It still detects trailing spaces and indentation errors. Do not normalize the frozen implementation files to satisfy default Git whitespace settings; that would change lineage identity. The local rehearsal runs this configured check too.

The workflows must be present on the repository's default branch before manual dispatch. After pushing:

```text
gh workflow run verifier-ci.yml --repo OWNER/REPO --ref main
gh run list --repo OWNER/REPO --workflow verifier-ci.yml
gh run watch RUN_ID --repo OWNER/REPO --exit-status
```

Record the run URL and source commit; inspect all eight full-suite/native-limit jobs and all twelve cross-platform consumer jobs. Do not replace hosted results with the local Windows rehearsal. Actions upload producer/consumer evidence; review each consumer's eight verified producers and exact tested release digest. The CI distribution is an intermediate artifact, not an authenticated operator release.

## Configure remote protections before tagging

Configure the `verifier-release` environment in GitHub:

- At least one required reviewer and prevention of self-review.
- Explicit selected deployment refs: exactly the tag pattern `verifier-v*`; no branch deployment rule.
- Disable administrator bypass where exposed. Restrict who can edit environments and workflows.
- Configure an active repository tag ruleset for `verifier-v*`, restricting creation to authorized release maintainers and blocking updates/deletion. Review its bypass list. Require review for default-branch/workflow changes.

The release preflight reads the environment and deployment-policy API with `actions: read`, requires the reviewer/self-review and exact tag policy, and rejects explicitly enabled admin bypass. It runs before expensive matrix CI and again in the publish job after environment approval. Missing/inaccessible configuration fails closed. If GitHub omits the admin-bypass field, the operator must inspect that setting in the UI. Repository tag rulesets and reviewer identities still need operator review; the tool does not claim to validate those permissions. GitHub plan/visibility must support the required protections and artifact attestations; do not weaken the checks to accommodate an unsupported plan.

Read-only inspection commands:

```text
gh api --method GET repos/OWNER/REPO/environments/verifier-release
gh api --method GET "repos/OWNER/REPO/environments/verifier-release/deployment-branch-policies?per_page=100"
gh api --method GET "repos/OWNER/REPO/rulesets?includes_parents=true"
```

GitHub documents the [environment API and its Actions read permission](https://docs.github.com/en/rest/deployments/environments) and [environment protection availability](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments). These remote operations are not performed by the preparation tool.

## Prepare and dispatch the immutable release tag

After the exact reviewed commit passes hosted CI, ensure it declares `verifier/VERSION` as `1.0.0`, has no changes/untracked files and matches the remote reviewed main commit. Inspect any existing local/remote tag first. Record the full 40-character commit SHA; substitute it below:

```text
git tag -a verifier-v1.0.0 FULL_REVIEWED_COMMIT_SHA -m "BandPilot trusted verifier 1.0.0"
git show --no-patch verifier-v1.0.0
git push origin refs/tags/verifier-v1.0.0
gh workflow run verifier-release.yml --repo OWNER/REPO --ref verifier-v1.0.0 -f version=1.0.0
```

These are operator commands, not actions already performed. Never force-move an existing tag. `workflow_dispatch` on the exact tag/version is mandatory; pushing a tag alone does not publish. A branch dispatch, mismatched version or missing protections now fails the preflight instead of silently skipping the release. GitHub's [workflow-dispatch instructions](https://cli.github.com/manual/gh_workflow_run) describe the CLI behavior.

The release runs its own complete reusable matrix at the tag, then waits for environment approval. Before approval, review the commit and CI evidence, eight-producer coverage and tested archive digest. The publication job rechecks protections, rebuilds the clean tagged source, compares the exact ZIP bytes with the tested archive, obtains OIDC provenance and creates a release without clobbering assets. Required checks cannot be substituted with the earlier development candidate.

## Authenticate the published result

Download release assets into a fresh directory using a trusted GitHub CLI. Compare the published ZIP digest with the workflow evidence, then authenticate its repository/workflow/tag/commit before extraction:

```text
gh attestation verify bandpilot-verifier-1.0.0.zip --repo OWNER/REPO --signer-workflow OWNER/REPO/.github/workflows/verifier-release.yml --source-ref refs/tags/verifier-v1.0.0 --source-digest FULL_REVIEWED_COMMIT_SHA --deny-self-hosted-runners
```

Preserve verified ZIP, digest, build metadata, provenance and run URLs. Then follow [trusted verifier installation/use](TRUSTED_VERIFIER.md). Bundle restoration does not authorize a soak resume, Testnet orders or live trading. A failed publication may leave a partial release/attestation: inspect and resolve it explicitly rather than replacing assets automatically.

Remaining external inputs are the intended GitHub repository, real commit identity, repository/admin access, actual hosted matrix results, configured reviewers/tag rules, explicit release approval and independently checked publisher provenance. None are inferred from local rehearsal success.

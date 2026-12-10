# Release protections and reviewer onboarding

Observed 2026-12-10 for neecomtech/BandPilot. Verifier 1.0.0 remains unpublished; live trading remains disabled.

## Active protections

- [Main independent review and verifier CI](https://github.com/neecomtech/BandPilot/rules/29230701), active branch ruleset 29230701, matches refs/heads/main. Requires a pull request, one approving review, dismissal of stale approvals, approval of the latest push by someone other than its pusher, resolved review threads, and all 21 verifier CI contexts originating from GitHub Actions (integration 15368), tested against the latest base. Blocks deletion and non-fast-forward updates. Empty bypass list, including no administrator bypass. All files, including workflows, are covered. GitHub returned additional defaults for allowed merge methods and extra approval on unattributed changes; read-back is retained locally.
- [Verifier release tag freeze](https://github.com/neecomtech/BandPilot/rules/29230699), active tag ruleset 29230699, matches refs/tags/verifier-v*. Blocks creation, updates and deletion, with an empty bypass list. This is a deliberate complete freeze while no release is authorized; no release maintainer can currently create a matching tag. Future authorized creation needs a separately reviewed creation-only permission/ruleset; preserve independent update/deletion blocking without bypasses.
- verifier-release.yml remains disabled_manually. Zero release tags and zero releases. Read-only default workflow tokens remain configured.

Read-back evidence and original settings: data/github-protections-setup/{before,applied-1,applied-2,effective-main,verified-state}.json. No runtime or frozen lineage sources changed. Prior independent-review packet is an immutable earlier snapshot: its statement that no rulesets existed describes its preparation time, not current state. Do not edit that packet in place.

## Pending reviewer and environment

Only neecomtech is currently a collaborator. The owner must identify a different person who can independently review the Python/security/release implementation, and provide their exact GitHub username. A second account owned by the same person does not provide independent review. Do not substitute a bot, author or placeholder reviewer.

The user has been asked for the username and confirmation of independence. No invitation or notification has been sent. Once identified, verify their GitHub identity and agreed access; invite them as a collaborator and wait for acceptance. This personal-account repository gives collaborators write access, which allows their approving PR reviews to satisfy required review. Public read access alone permits inspection but does not supply the required approving-review permission. See [GitHub collaborator permissions](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/repository-access-and-collaboration/permission-levels-for-a-personal-account-repository) and [required reviews](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets).

After acceptance, configure verifier-release with that actual required reviewer, prevent_self_review=true, can_admins_bypass=false and deployment_branch_policy={protected_branches:false, custom_branch_policies:true}. Add exactly one selected deployment policy of type tag and name verifier-v*. Read back and run tools.release_activation.validate_environment against the returned environment and policies; independently inspect reviewer identity, admin-bypass control and tag rules. Do not create an unreviewed environment as an interim substitute. No secrets are needed for this offline verifier.

The release environment is not created yet. Release preflight continues to reject missing configuration, and the workflow and tag freeze remain closed. GitHub settings administrators can edit rulesets themselves; an empty bypass list prevents bypassing ref updates, not an administrator from changing policy. Review policy changes independently.

## Review and publication remain separate

Provide the [independent-review handoff](INDEPENDENT_REVIEW_1.0.0.md) and its preserved local evidence packet, and record the reviewer's authenticated assessment against the full source commit and artifact digest. Required PR approvals cover future changes; they do not retroactively review the original import. Do not claim a documentation PR approval reviews all candidate code.

Main can no longer receive direct pushes. Future changes must use feature branches and reviewed PRs with all required CI checks. A commit using [skip ci] cannot satisfy those required checks until CI is explicitly run. No exception is granted for agent-authored documentation.

Keep publication disabled and tag creation frozen until independent source review, environment setup, tag-maintainer policy review and separate publication authorization are complete. Then follow GITHUB_ACTIVATION.md for the immutable exact-tag matrix, independent environment approval, clean reproducible rebuild, tested artifact equality and authenticated provenance. None of those publication actions is performed by setting up these rules.

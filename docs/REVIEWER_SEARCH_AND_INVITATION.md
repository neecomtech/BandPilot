# Reviewer search and unsent invitation

Prepared 2026-12-10. No reviewer selected, contacted, invited or approved. Owner subsequently chose volunteer referrals first; timetable remains undecided. The professional draft is retained as an unused alternative. Verifier 1.0.0 remains unpublished; live trading stays disabled. The release workflow remains disabled and release tags frozen.

## Shortlist and approach

These are leads for an initial inquiry, not confirmed engagements or endorsements of a particular individual. Availability, price, conflicts, exact Python expertise and willingness to act as a GitHub environment reviewer must be confirmed directly. Do not treat company experience as proof of the assigned individual's qualifications.

| Lead | Reason to approach | Official route |
| --- | --- | --- |
| Trail of Bits — first technical-fit inquiry | Published audit of PyPI's Warehouse and deployment infrastructure, plus Python signing/provenance work. This overlaps the verifier's isolated Python execution, artifact authentication and release workflow. | [Contact form](https://trailofbits.com/contact/). Evidence: [PyPI audit](https://blog.trailofbits.com/2023/11/14/our-audit-of-pypi/) and [sigstore-python work](https://blog.trailofbits.com/2023/01/13/sigstore-python/). Ask for a scoped proposal; no pricing assumption. |
| Radically Open Security — alternative provider inquiry | Offers code audits. Ask specifically for a named reviewer with Python archive parsing, operating-system process supervision and GitHub Actions/provenance experience; this combination has not been verified for an assigned person. | [Services](https://www.radicallyopensecurity.com/services/), [official contact](https://www.radicallyopensecurity.com/contact/): info@radicallyopensecurity.com. Commercial scope/fee to be confirmed; nonprofit status does not imply free work. |
| OWASP community — referral route if seeking a volunteer or individual consultant | Community and local chapters can be a route to meeting application-security practitioners. This is a referral request, not an OWASP audit service or an assurance of volunteer availability. | [Join the community](https://owasp.org/join-community), [chapter/contact guidance](https://owasp.org/contact). Use a relevant channel only after checking its posting rules. |

Start with the professional inquiry if a paid review is feasible; request a bounded initial scoping proposal before committing expenditure. If only volunteer review is feasible, use the referral draft below and let candidates define a realistic scope. Do not lower the required independence or substitute automated scanning for the named human review. No claim is made that either provider will accept a small engagement or provide ongoing deployment approvals.

## Screening before appointment

Ask each proposed individual for:

- A verifiable name/GitHub username and two relevant public reviews, reports or references showing Python security and CI/release security work. Review demonstrated archive/path/link/bounds handling, isolated execution and integrity-before-import knowledge; ask about Windows/Linux process/accounting races too.
- Confirmation that they are a different person from the author/release initiator, did not author the candidate, and disclose prior involvement, financial interests or other conflicts. A paid independent review is possible, but compensation must not depend on an approving outcome.
- A written scope, deliverables, fee or explicit volunteer basis, availability, estimated effort, exclusions, retest terms and how findings will be handled. Ask permission before naming a reviewer publicly.
- An authenticated report tied to the full candidate commit and digest, checks actually performed, findings and explicit disposition of the two unrecovered historical exceptions. No approval guarantee.
- Separate confirmation whether they will provide (a) source/security assessment, (b) required GitHub PR approval, and/or (c) environment deployment review. These are distinct responsibilities. If they offer assessment only, retain the report and find another independent person for repository/environment approvals; do not fabricate a reviewer account or promise access they have not accepted.

Begin with the public repository and documents; no write/admin permission, credentials, trading keys or secret-bearing files are needed to assess suitability. Grant collaborator access only to a selected, verified person after the owner confirms identity and agreed role. On this personal-account repository, a collaborator can write to unprotected branches; main remains protected. No admin or rule bypass should be granted for review. Verify current role/permission requirements when onboarding the selected person. Use RELEASE_PROTECTIONS.md for environment setup after invitation acceptance.

## Professional inquiry — ready to personalize, not sent

Subject: Independent Python/security review inquiry — BandPilot offline verifier 1.0.0

Hello,

I maintain BandPilot, a public single-user trading application, and am seeking a named independent human reviewer for its unreleased offline lineage verifier. The review concerns offline verification/restoration and release security. Live trading is disabled, and verifier 1.0.0 will stay unpublished pending review and protected release approval.

Repository: https://github.com/neecomtech/BandPilot

Candidate commit: acf934ba1e36a10243a3abae55005f96f468df72

Unreleased CI ZIP SHA256: 96b31c22e3fb6a9625cce99a88733dc44f4a2b81dba7b26eb2ce0664577147bb

Review brief: https://github.com/neecomtech/BandPilot/blob/ec9bb7e/docs/INDEPENDENT_REVIEW_1.0.0.md

The Python 3.11–3.14 standard-library verifier has a narrow verify/restore interface. Requested scope includes untrusted ZIP parsing and bounded extraction, integrity checks before import, isolated launcher execution, source-pinned migration compatibility and preserved budget ancestry, reproducible packaging, and GitHub Actions/tag/environment/OIDC provenance controls. Please assess the Windows/Linux resource-observation corrections and their tests as part of that scope.

All 21 final CI jobs passed: 1,352 suite tests and 96 cross-platform bundle verification/restoration results. CI is supporting evidence, not an independent security review. Two historical intermittent failures lost their original child exceptions; later work confirmed observation races, but neither original cause is conclusively recovered. We need an explicit reviewer assessment of that residual uncertainty.

A preserved approximately 12 MB evidence packet is available on request, with source, raw synthetic diagnostics, migration proof, all final matrix artifacts and a SHA256 manifest. Its ZIP SHA256 is d2b40994177d72bf2104e15b55ad32ac500640c25a5cc6a2c07ee1fa95c5dad5. It is not publisher-attested provenance. No trading credentials or production access are needed. Please inspect source and evidence before executing supplied tools.

Could you propose a suitable individual, relevant Python/release-security work samples, conflict/independence statement, scope and exclusions, availability, estimated effort, quotation and retest terms? My budget and timetable are not set; please provide a proposal before any paid work begins. Findings and any approval must be independent of the outcome or fee.

Please also say whether the reviewer could separately act as an authenticated GitHub PR/environment reviewer after appointment, or whether your service ends with the written assessment. Repository access and deployment approval would be agreed separately. This inquiry does not authorize a release, changes to protections, live trading or any expenditure.

Thank you,
neecomtech
BandPilot maintainer

## Community referral draft — not posted

Hello, I maintain https://github.com/neecomtech/BandPilot and am looking for referrals to an independent human reviewer with Python security and GitHub Actions/release-provenance experience. The scope is an unreleased, offline verify/restore tool: untrusted archive handling, isolated execution, source/integrity checks, durable-state ancestry and cross-platform supervision corrections. Live trading is disabled and publication is blocked pending independent review.

The review brief is https://github.com/neecomtech/BandPilot/blob/ec9bb7e/docs/INDEPENDENT_REVIEW_1.0.0.md. A preserved synthetic evidence packet is available. Two original intermittent worker exceptions were lost, and their residual uncertainty needs explicit assessment. No trading keys or admin access are needed. Budget/timetable are undecided; please state whether you are offering volunteer review or a paid proposal, relevant public work, availability and any conflicts. Please do not start paid work or assume release approval is requested by this referral inquiry. Thank you for any suitable introductions.

## Next actions

Owner chooses budget route and recipient/channel, personalizes the relevant draft and authorizes sending if desired. No contact form submission, email, community post, review request or GitHub access invitation has been sent. Track replies and verify a proposed individual's identity before onboarding. Preserve the existing evidence packet unchanged; current ruleset state is documented separately in RELEASE_PROTECTIONS.md. Do not grant access to a firm-wide account as a substitute for identifying the actual independent person.

Selected volunteer route: see [OWASP SCVS channel choice and tailored messages](OWASP_VOLUNTEER_REFERRAL.md). Use its moderation check and volunteer-specific invitation instead of the earlier budget-undecided community draft. Nothing has been posted.

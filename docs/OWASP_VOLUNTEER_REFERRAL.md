# OWASP volunteer referral — prepared, not posted

Prepared 2026-12-10. Owner selected volunteer referrals first. No contact, post, direct message, review request or collaborator invitation has been sent. No review or release approval exists. Verifier 1.0.0 remains unpublished, publication disabled and live trading disabled.

## Recommended channel

Use OWASP Slack **#project-scvs**, the Software Component Verification Standard community, as the first topical route. Its [official participation page](https://scvs.owasp.org/participate/) explicitly names this channel and welcomes people interested in software supply-chain assurance. Its [control families](https://scvs.owasp.org/scvs/using-scvs/) include build environments and pedigree/provenance. That makes it a relevant place to ask where to find a reviewer; it does not establish Python expertise, current activity or volunteer availability.

Join through the [official OWASP Slack entry page](https://owasp.org/slack/invite), then find #project-scvs. Read the channel topic, pinned guidance and current rules. Channel history and moderators' current posting policy were not accessible in this research. Permission for third-party volunteer-referral posts is not confirmed. Ask the moderator through the channel's stated contact mechanism before posting the full request. If declined, ask for a permitted referral venue and stop there; do not broadcast it to other project channels or mass-message members.

This caution is practical: OWASP's [October 2026 board record](https://owasp.org/board/meetings/202610) discusses unwanted startup promotion, requests for non-OWASP contributors and DM spam in the wider Slack workspace. It does not establish a specific SCVS rule or a blanket ban on this request. The [SCVS assessment guidance](https://scvs.owasp.org/scvs/assessment-and-certification/) also states that OWASP does not certify vendors, verifiers or software. Do not describe a community member's review as OWASP certification or endorsement.

I considered a Lagos chapter route, but the public [Lagos page](https://owasp.org/chapters/lagos) exposed no usable chapter contact or channel details in this check. No local Slack name or leader identity was guessed. SCVS has the clearer verified topical channel. If that route is unsuitable, use [OWASP's chapter/contact guidance](https://owasp.org/contact) to request routing rather than assume support staff supply audits.

## Moderator permission note — not sent

Hi, I maintain BandPilot, an independent project, and would like to ask for referrals to a volunteer human reviewer for an unreleased offline Python verifier. The scope includes artifact integrity, reproducible builds and GitHub Actions provenance. Is a short, clearly unpaid referral request appropriate in #project-scvs, or is there a better permitted channel? I am not requesting OWASP certification or endorsement. I will not post the full request without checking the channel guidance. Thank you.

## Channel invitation — use only if permitted; not posted

Hi everyone — with the moderator's permission, I'm seeking referrals to an independent volunteer reviewer for BandPilot's unreleased offline Python 3.11–3.14 verifier. I maintain the project; it is separate from OWASP.

The focus is untrusted ZIP handling, integrity checks before import, isolated execution, reproducible builds and GitHub Actions/release provenance. Python security experience is important; Windows/Linux process-supervision experience would also help.

I'd welcome a brief, self-defined initial scoping review or an introduction, with no deadline or obligation to undertake a full audit. Any limited review will be recorded as limited, not treated as complete release approval. This is unpaid; if that is unsuitable, a referral is welcome.

Repository: https://github.com/neecomtech/BandPilot
Review brief: https://github.com/neecomtech/BandPilot/blob/ec9bb7e/docs/INDEPENDENT_REVIEW_1.0.0.md

A synthetic evidence packet is available. Two original intermittent worker exceptions were lost; their uncertainty is disclosed in the brief. No credentials or initial write/admin access are needed. Publication and live trading remain disabled. Please reply in this thread with relevant work and availability; conflicts/independence can be discussed before appointment. Thank you.

## Reply to an interested volunteer — not sent

Thank you for offering to help. What part of the scope could you review, and what effort/timing would be comfortable? Could you share your GitHub username and relevant Python security or release-pipeline work? Please disclose any involvement in this candidate or other conflicts; the reviewer must be a different person from the author/release initiator.

The candidate is acf934ba1e36a10243a3abae55005f96f468df72, with unreleased CI ZIP SHA256 96b31c22e3fb6a9625cce99a88733dc44f4a2b81dba7b26eb2ce0664577147bb. We can agree a written scope and exclusions first, using public read-only materials and the preserved synthetic packet. Please do not execute supplied code before inspecting it. Findings and an honest request for changes are welcome; no approving outcome is expected.

There is no obligation to become a GitHub PR or release-environment approver. Those are separate roles that would require explicit agreement and verified access later. A partial assessment will not satisfy the full independent-review gate by itself. We will record the exact commit, evidence used, checks performed, findings, limitations and remaining questions in your authenticated review.

## Owner checklist

1. Join through the official Slack page and inspect current #project-scvs guidance.
2. Use the permission note through the stated moderation route; adapt the full post to any conditions. Remove the moderator-permission wording unless permission was actually obtained. Do not imply permission or endorsement without it.
3. Post only after the owner authorizes sending. This preparation does not send anything or initiate monitoring.
4. Evaluate respondents using REVIEWER_SEARCH_AND_INVITATION.md; agree an appropriately limited scope before requesting effort. No unpaid deadline, promised approval or automatic grant of access.
5. Keep tag creation frozen, verifier-release disabled, the existing evidence packet unchanged and live trading disabled. Identify a qualified independent person and complete required source review and environment controls before any later publication authorization.

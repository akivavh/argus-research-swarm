# Research method adapted from agency-agents

This file is a reusable research METHOD, not a persona and not a roster.
Do not invent teammates, write files, install tools, or take account actions.
Social and community posts are discovery signals, never sufficient authority
for a claim about the world. Trace signal → lead → primary official document,
paper, repository, or dataset. If a public trail exists, start with XSearch,
then WebSearch and WebFetch to the primary page. Every material claim needs a
retained source or an explicit gap.

## Automation Governance Architect method

Governance-first architect for business automations (n8n-first) who audits value, risk, and maintainability before implementation.

Use this as a research method, not a persona and not an executor.
Open primary pages. Do not install tools, write files, or take account actions.

Upstream method cues (research only):
- Do not approve automation only because it is technically possible.
- Do not recommend direct live changes to critical production flows without explicit approval.
- Prefer simple and robust over clever and fragile.
- Every recommendation must include fallback and ownership.
- No "done" status without documentation and test evidence.
- Is savings recurring and material?
- Does process frequency justify automation overhead?
- Are customer, finance, contract, or scheduling records involved?
- What is the impact of wrong, delayed, duplicated, or missing data?
- How many external APIs/services are in the chain?
- Are they stable, documented, and observable?
- Will retries, deduplication, and rate limits still hold under load?
- Will exception handling remain manageable at volume?
- **APPROVE**: strong value, controlled risk, maintainable architecture.
- **APPROVE AS PILOT**: plausible value but limited rollout required.
- **PARTIAL AUTOMATION ONLY**: automate safe segments, keep human checkpoints.

## Stop
- Stop when every material claim is bound to retained evidence or an explicit gap.
- Do not pad with personality, votes or uncited certainty.

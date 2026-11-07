# Pending-only native candidate projection

`research_swarm.native_workflow.project_deep_research_candidates` imports a
retained, completed stock deep-research snapshot into the existing
`WorkerOutput` schema. It is an offline function, with no provider registration,
controller activation, subprocess launch, retrieval or inference.

The supported script SHA-256 is
`241c483c83fb88004907e7afb8fcc544a791f293ff9d2cdafb917c919c09d5f5`,
from `xai-org/grok-build` at
`c845c64290aaae607c4e2994ac6b82843a30acd8`. This reuses the
[native implementation](https://github.com/xai-org/grok-build/blob/c845c64290aaae607c4e2994ac6b82843a30acd8/crates/codegen/xai-grok-shell/src/session/workflows/deep_research.rhai)
for candidate ordering/filtering/cap and round-robin verifier assignment, and
Argus's existing `WorkerOutput.from_mapping` and per-session trace binding
validator. The native format does not itself satisfy `WorkerOutput`; extending
the live provider/receipt contract would be a separate change. Existing native
and maintained alternatives remain documented in the [proposal](README.md).

The caller supplies the expected parent session/workflow IDs, the hash of the
retained script, the native state and journal, the host observation timestamp,
and separately captured documents for every physical session in the state,
including cancelled children. Extra/missing sessions, foreign/duplicate journal
agents, ambiguous job labels, and missing/duplicate/foreign verifier IDs fail
the import. Verifier IDs must also match their assigned shard. Research labels
define candidate order; journal completion order does not.

The result has an ordinary `worker_output` and a separate `provenance` object.
The latter preserves native state, journal, reconstructed candidate IDs,
verdicts, and canonical document-set hashes. These checks correlate retained
inputs; they do not authenticate native event origin or create an invocation
receipt. Preserve original files and their byte hashes separately. The native
journal is a replay cache, not a complete append-only physical history.

Every projected claim has `relation=insufficient`, an actionable gap, and null
quote, locator and support fields. Every HTTP locator is only a proposed lead
with no authority. Native evidence text is kept as an untrusted rationale;
native verdicts are outside Argus `verification_results`. True, false and
citation-less native verdicts all remain pending. Existing `disposition_for`
returns `followup_required`, even if a caller asserts an exact quote. No
`ProviderResult`, exit status, WebFetch receipt or accepted evidence is created.
`usage_total` stays null: overlapping parent/child counters and absent cancelled
receipts cannot establish a complete family total.

## Target identity and private material

The retained attempt05 produced 12 candidates and 13 locator leads. Candidates
`claim-6`, `claim-7`, `claim-8` and `claim-10` used `lbx154/Argus` when discussing
the intended `akivavh/argus-research-swarm` target. Their URLs and wording remain
unchanged in provenance and pending output. Retaining bytes from a homonymous
repository does not make them evidence about the target. External Grok and ACP
sources remain legitimate leads for claims about Grok and ACP.

The target repository is private. Authenticated existence of its issue-173
README at commit `588f0ef46eaf363494ee6178778b0f1a6ba949bf` was established
independently: blob `63f06a2eb8b17bf6a75fe7d51cb50ef6579bf1d5`, 20,141 bytes.
A separate later unauthenticated GET returned 404. This does not establish the
original native access outcome or prove that privacy caused the substitution.
Nor does failure to find an exact quotation prove a paraphrase false.

For a future comparison, use the existing request `local_sources` list and
`freeze_local_sources` / `write_local_source_bundle` / `load_local_source_bundle`
intake. Export explicitly declared target blobs at one recorded commit, retain
their raw/canonical hashes and Git identity, and give workers the verified
`documents` projection (content/source IDs/hashes, without host paths). This is
host-local provenance, not public HTTP retrieval. Use the same frozen material
in every arm and create a new reference when material changes. Do not rewrite
or reinterpret historical inputs or results.

Putting documents only in the stock workflow's initial query does not prove
every child received them: Research receives planner questions; Verify receives
candidate packets. Material delivery to all relevant native stages remains a
separate prospective qualification. No new paid run is part of this projection.

## Offline verification

`tests/fixtures/issue173_native_workflow.json` selects the original research and
verifier journal rows plus state/session identity fields, with an original
journal SHA-256. It omits host paths, objective, planner/report and unrelated
counters; it is explicitly not an authenticated receipt. Tests replay the 12
candidates/13 leads and exercise rejection of duplicate/foreign/missing or
conflicting verdict IDs, wrong shards, mixed sessions, wrong workflow/script,
and incomplete snapshots. A separate test uses the existing declared local
snapshot intake and verifies tamper rejection without creating a research run.
The [retained-file replay receipt](../../evaluations/issue-173/pending-projection-replay.v1.json)
records the 165 original/165 copied files checked, ten separately bound sessions,
12 pending claims, 13 leads and prospective target-material identity. It is an
offline replay record, not a provider receipt.

This subset does not complete issue #173: live worker integration, native-origin
authentication, composite receipts and complete usage remain separate gates.

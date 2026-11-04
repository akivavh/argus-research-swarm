# Native default-path case and empty-host regression

Refs #278 and PR #301. The result below is negative evidence, retained without
changing its acceptance criteria or replacing its inputs with another topic.

## Execution and admission history

The question concerns the official Grok Build/xAI capabilities and release
evidence Argus can rely on for X-first discovery and primary-web follow-up.
The real [release post](https://x.com/SpaceXSI/status/1991284813727474073), its
[official release page](https://x.ai/news/grok-4-1-fast), the current primary
documentation targets and exact per-member queries were frozen before dispatch.
Official X oEmbed confirmed the original post ID, publisher, dated text and link.
Two existing profiles were pinned: `source-first-primary` and
`source-first-community`, both version `1.0.0`. The provider remained
`grok-4.6`, with the same isolated native candidate and zero proposal budget.

The initial service run, `rs_01M6H25T3TP4GSV7FQQY6SMCZ4`, omitted the required
explicit token budget and consequently sealed the native default. This was an
operator admission error. Native cancellation terminated both in-flight attempts;
the original request and history remain unchanged. Its 47-file archive is valid,
sealed and MATCHED, digest
`f056e6b90bb1217d535716919b647d31c82aaa9acfbc245f51a36e5785bf5eea`.
All nine indexed artifacts were fully read back and hash-matched. With no
authoritative provider receipts, its consumption is unknown; the observed meter
value is not evidence of zero cost. It establishes no functional verdict.

One native continuation was authorized to correct that admission error:
`rs_01M6H2RHFHGBBBBT07GBR5WAM6`, with the cancelled run as `continuation_of`.
Its normalized request was checked before dispatch and read back afterwards:
the explicit budget was the only changed request field. The roster, queries,
lead, model, candidate and original frozen oracles were preserved. Native prior
ingestion truthfully recorded a CANCELLED parent with no completed claims.

## Result at the clean reference revision

The detached worker used clean revision
`f48957d7806cc2483706781629e402d4341ece88`. Both derived call lists begin with
XSearch, but both native plan observations are `order_unobservable`: traversal
order is not substituted for established chronological compliance. The records contain
19 XSearch, 15 WebSearch and 39 WebFetch calls. Before host follow-up, the
ledger contained 47 claims: 13 `only_x`, 14 `only_web`, three `x_verified_web`
and 17 unclassified. The three already verified claims are discovery results;
they do not demonstrate successful host follow-up.

The frozen host manifest selected all 13 X-only claims, in two per-member
batches of seven and six. Every target ID and text hash in each actual prompt
matched its manifest entry and objective table. Both commands allowed
WebSearch/WebFetch and denied XSearch. Their system/prompt first instruction
explicitly suspended discovery obligations and required WebSearch before JSON.
The captured metadata does not establish why the model chose to stop.

Both native stdout envelopes ended after one turn with zero tool calls, empty
sources/claims/gaps/coverage, and worker stop reasons `tooling` or `in_progress`.
Their summaries announced future searches. The controller accepted both attempts
as COMPLETED and marked all 13 targets `target_omitted`. No target gained new web
evidence. This is an accepted premature termination, rather than an observed loss
of IDs during evidence merge. The case does not meet its original criteria.

All four physical receipts were MCP_READY with clear native current-turn audits.
The continuation recorded 2,163,742 tokens, including 47,274 in the empty host
attempts. That is not a complete expected host-cost estimate, and the combined
cost with its cancelled parent remains unknown. The admission estimate retained
`projected_total=null`, `projection_complete=false` and
`host_cost_unmeasured=true`; no campaign reservation or override was used.

The continuation archive is valid, sealed and MATCHED, with 311 checked files:
`d67af055e6c2eb7843bc329a426271e64698efbe73f62dbee6fe541da8c8f6ad`.
All 126 indexed artifacts were fully paged and hash-matched against their index
and local bytes. The original negative audit is preserved at SHA-256
`499f974df2467225f281bf9069ed687a8e9375092f3e7add0b311b46bc8eede3`.

## Trace reconciliation

Two original auditor checks compared raw trace call dictionaries directly with
receipts enriched later by the host. The differences were exactly
`artifact_sha256`, `artifact_source_id`, `artifact_payload_kind` and
`raw_http_response_verified`, added by the provider's existing retention path.
All 73 ordered core call records match, including IDs, names, argument/result
hashes, statuses and timing fields. All 35 added payload hashes match indexed
files already read back in full. This checks the records and bytes, rather than
inferring agreement from equal counters. The original audit is unchanged; the
separate reconciled audit has SHA-256
`65908f38786c70445f21d858c8dfe07fb0ebe227c8f1daac36413e5be1554d7e`.
Its functional verdict remains negative.

## Minimal correction and verification

The controller explicitly excluded `web_followup` from the existing empty-output
staging guard and empty-turn retry eligibility. The same classifier already
recognizes both captured output shapes as unfinished. Reuse that classifier,
the bounded retry allowance and execute-now/same-session recovery. Retry the
same target batch, select its permitted web tool, and never reassign these target
IDs to another member. The frozen manifest is not rescanned. This closes the
code exemption without introducing another retry framework or changing prompts.
The existing [mechanisms and alternatives](evidence-and-alternatives.md) remain
the basis for that choice.

Regression tests were written and observed failing before the controller change.
They check recovery of zero-tool host turns, identical batch/claim identity and
the first same-session resume, web-only retry instructions, bounded exhaustion
without reassignment, and no repeated discovery pass. The pre-existing omission
case now omits one target beside an addressed target, preserving its distinction
from a completely empty batch. All 230 issue-specific tests pass. The complete
`scripts/verify_gate.py` passed with 1,789 collected tests at
`2026-11-03T16:42:44.573549Z` (gate receipt SHA-256
`d6485c8ae5a07a823c0f13ce197048e5425ba5ae513733fd64fd0822e8edb3d7`).
The existing classifier was also replayed directly against both captured native
output/receipt pairs, with zero provider calls, and recognized both as unfinished.
Any material real recheck is recorded separately; the negative native case is
not overwritten by the correction.

## Authorized material recheck: host not exercised

Native continuation `rs_01M6H4Y1D08M0EJ879Q7EF6F6D` used clean correction
revision `2473ab1027dd14f3802942f463809b956c1417c2`, with the negative reference
as `continuation_of`. Its archived normalized request is identical to that
reference, including the explicit operational ceiling and acknowledgment false.
The profile pins, model, candidate, queries, release lead and frozen oracles were
unchanged. All four CI checks passed on this material code revision.

The native prior projection retained all 47 claim IDs, 29 sources and 18 followups,
but shortened two of the 13 prior target texts. More importantly, the continued
ledger has no evidence packets on any of its 47 inherited claims. New discovery
produced 31 additional claims and 31 packets. At the host boundary the derived
classes were nine `only_web` and 69 unclassified: **zero `only_x` targets**.
Consequently no host branch ran. This is not a successful real demonstration of
the host correction, and it is not an exact replay of the original 13 targets.
The original target ledger and backing evidence remain sealed in the reference;
no record was edited to simulate their inheritance.

Five physical discovery receipts recorded three INITIAL_PHASE_EMPTY failures
and two completed attempts, with 15 XSearch, 15 WebSearch and 19 WebFetch call
records. Both members' initial attempts lacked tools. Their final native plan
observations remain `order_unobservable`; the first-item position in a derived
receipt list is not substituted for that native observation. All five MCP
snapshots were READY and current-turn audits clear. Recorded usage was 1,432,472
tokens. This recheck plus the reference has 3,596,214 known tokens; the total
including the initial cancelled admission remains unknown.

The recheck archive is valid, sealed and MATCHED, with 255 checked files, digest
`24710a3516c759162c8130db3babef6c6fdfb03f297e192ff524e5ab9e9b8789`.
All 106 indexed artifacts were fully read back and hash-matched. Its audit
SHA-256 is `3204da7df624b4953ee293250c0e16d6cee294ce501e0bb8b7b2e880838c08ac`.
The original reference audit still hashes to
`499f974df2467225f281bf9069ed687a8e9375092f3e7add0b311b46bc8eede3`.
The original acceptance criteria remain unmet. PR #301 stays draft and the issue
stays open; no further provider execution or automatic retry follows this result.

## Exact offline reconstruction and phase preparation boundary

The unchanged `scripts/replay_sealed_run.py` reconstructed the original reference
in an isolated copy, using the catalog-recorded seal as its external anchor.
All 13 target IDs, text hashes, owners and evidence-packet hashes match, all
remain `only_x`, and all 70 retained artifact files match their sealed hashes.
The 311 inventoried files in both original and copy remained unchanged. No
provider was called. The proof SHA-256 is
`0ff9c53e79b0d858a0c7694e6bfe4afc2184f9af1e11cb40abed982d142fd173`.
The replay request equals the archived request; the controller's additional
empty `local_sources` array explains its sole shape difference.

An isolated catalog-backed phase preparation allocated
`rs_01M6H9Q5BT9JXJQFGMFF7W1N81` without launching a worker. It stopped before
dispatch: native graph synchronization rejects a new branch already MERGED
(`new branch branch:roster-root must begin PENDING`). Creating artificial
discovery transitions to circumvent that guard was not attempted. A copied
profile artifact also collided with the native profile archive's canonical
path; database uniqueness was not bypassed. The preparation record was
cancelled natively, with zero provider calls and no worker launched. The
obstacle/provenance report SHA-256 is
`5979dd94a6c9fd2834cf2b73ab2201ab8c76b62e0e8f9dfc66c322be9dc4c213`.
This establishes a boundary of that catalog-backed route, not a successful
live phase replay or a claim that every standalone controller route is impossible.

## Fresh normal case: duplicate evidence-row identities

After the native phase-import route stopped, one separately authorized fresh
`start_research` case ran as `rs_01M6HA91XFMAKJBAG3VG1RX66R`, without continuation
or imported state. The clean worker used `9e17b103ed26748397e9bf2712f5d111b0d62e61`;
its executable source was unchanged from material correction `2473ab1`. The
complete archived request, two pinned profiles, roster, model, candidate, queries
and operational ceiling were checked against the reference before dispatch and
read back afterwards. The reused request explicitly contains the sealed
`x_first` default; this case does not newly exercise default omission.

Discovery completed with 53 claims, 53 packets and 32 sources. Both native plan
observations remain `order_unobservable`: neither list position nor generic
timestamps establish the first invoked search. Ten genuine `only_x` targets
were frozen into member batches of six and four. Both host subprocesses ran,
used tools, and retained final outputs, but failed `WORKER_DUPLICATE_ID` with
`duplicate claim_id` before provider receipt/terminal publication. All ten target
outcomes are `access_failed`, with no merged host evidence. The run terminal
state is COMPLETED with PARTIAL_PROVIDER_FAILURE; it is not accepted.

The archive is valid, sealed and MATCHED, with 292 checked files and digest
`f04078da899abb2b5fde5bda1c1c4b34d576a552a74aab1ee6b517b51633f3b1`.
All 105 indexed artifacts were fully paged and checked for hash and size. The
negative audit SHA-256 is
`4d9015c9a0f5020a3ff22c7c903240c2a53cf4536d1a9694bb8e6442fcec448a`.
Its receipt-based `real_host_followup=false` records missing host receipts,
not absence of the captured host executions. The controller observes 1,990,762
tokens from discovery; both host receipts are missing. Complete authoritative
run usage remains unknown. Missing hosts are never assigned zero consumption,
and raw CLI usage observations do not repair the original budget meter.

### Exact failure boundary

Offline inspection rechecked all 292 sealed files, then used the existing native
current-turn reader to bind each host's prompt, readiness snapshot, session,
history and events. Both audits are clear. The last native assistant JSON equals
both CLI `structuredOutput` and the unmodified Argus parser's selected payload.
The concatenated `stdout.text` has earlier empty claim arrays; the final single
assistant message itself contains the duplicates. This rules out accumulation
by the Argus adapter for these captures. The two fresh host attempt/session
identities are distinct; the duplicated field is the worker row's `claim_id`.

The six-target output has 20 rows and six unique claim IDs; the four-target
output has 13 rows and four unique IDs. For example, the release-primary
`claim:x-only:cli-search-plugins` target occurs six times, and the maintainer
`claim:practitioner-cli-xsearch-x-only` target five times. The complete proof
retains every full ID, row hash, quote hash, source reference and relation.
Each repeated ID and text exactly matches its frozen target. Ordinary worker
claims are flat source/quote rows, so different evidence rows reused that same
canonical ID. The prompt and batch objective asked for exact target IDs/text;
the strict worker contract requires unique row IDs. `WorkerOutput.from_mapping`
reproduces the exact error on both original payloads, before namespace/merge.
The frontier proof SHA-256 is
`e440970f68c96e0cf4739cca3ff808abea4c03705b45838107bafa4cea47882f`.

### Minimal future-contract correction and offline limits

Reuse the existing `parent_claim_id`, without adding a worker schema or weakening
uniqueness: instruct each evidence row to use a unique local ID and the exact
target ID as parent, repeating its exact text. The host namespace boundary binds
such rows only to a target in its own frozen member batch, with matching text
hash and canonical owner. It retains the canonical claim's existing parent.
Changed assertions remain children; an outside-batch parent cannot alias a
target. All quotes, relations, source references and artifact hashes still pass
through normal retention and packet eligibility. Contradictory qualifying rows
remain explicit and produce a conflicting target outcome.

Three new controls failed before the change. The focused host group now passes
55 tests, and all 239 issue-specific tests pass. The pre-existing
`test_conflicting_rows_cannot_alias_a_target_through_the_last_local_id` and its
`WORKER_DUPLICATE_ID` expectation are unchanged. New controls cover multiple
citations, supporting/contradicting packets, quote/artifact hashes, canonical
parent preservation, changed text, owner/member binding, and outside-batch IDs.
The complete `scripts/verify_gate.py` exited zero with `passed: true` and 1,798
collected tests at `2026-11-03T19:00:44.996306Z`; its receipt SHA-256 is
`f30b07fb17e067e5eec74b3d68d9268158f18667ad93d9b85e5c73ae27e984b1`.

A separate **derived consumer fixture** copies the 33 captured rows and 43
source records, assigns unique row IDs, and moves each original target ID into
`parent_claim_id`. Every other field, quote, relation and source row is preserved.
Before the correction these rows create new claims; afterwards all 33 bind to
their original ten targets. No provider is invoked. The before/after proof hashes
are `f30c49a37274790a43c884ddf1f2614a6e6309e944e57ca0c3d7ea1623b111b9`
and `7d0ca0bff4908e3e63b068a5c5ad162927550fe17bd3971f22f1a7ecc8265d67`.
This transformed fixture tests the future contract's consumer, not automatic
acceptance of original captured bytes or adherence to the new prompt. Both
original payloads still fail strict validation; the original sealed run stays
negative and unchanged. No qualifying replay, real improvement or accepted
canary is claimed, and no automatic provider retry follows.

## Native observation order recovered without another run

The same fresh case's official export also retains `updates.jsonl`. Unlike a
recursive trace traversal, each typed ACP tool notification carries a native
`eventId`, prompt ID and tool-call ID. The inspected candidate source is clean
at `c845c64290aaae607c4e2994ac6b82843a30acd8`; all five relevant source files are
unchanged from official upstream `2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8`:

- [Native event IDs](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell-base/src/util/event_id.rs#L14)
  use a process-global, sequentially consistent atomic counter. The numeric
  suffix orders notification creation; call-ID suffixes and generic timestamps
  are not used as substitutes.
- [Notification generation/persistence](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/acp_session_impl/updates.rs#L287)
  stamps the current prompt ID and event ID, then preserves the ID when persisting
  the typed ACP notification.
- [Backend lifecycle handling](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/acp_session_impl/sampling_events.rs#L533)
  emits `ToolCall` with `in_progress` and a typed backend variant, followed by a
  correlated `ToolCallUpdate` on completion.
- [Sampler event conversion](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-sampler/src/stream/responses.rs#L493)
  obtains WebSearch starts from `ResponseWebSearchCallInProgress` and XSearch
  starts from `ResponseCustomToolCallInputDone`. These are observed lifecycle
  notifications, not physical dispatch timestamps from the backend.

The existing native current-turn reader binds both exports to their prompts and
sessions with clear audits. All 36 maintainer-trace and 33 release-primary
history calls have unique, typed `ToolCall` notifications and correlated call
IDs. Sorting their native event counters gives XSearch first in both sessions:
maintainer-trace starts at 119 and completes at 121 before its first web action
at 214; release-primary starts at 97 and completes at 99 before web at 180.
First WebSearch notifications occur at 299 and 191 respectively. Counters from
different sessions are not compared with one another. The proof retains each
full event/prompt/call ID and every tool-action counter, with SHA-256
`56dd4f3d9ba865eb84e8831e0cb860b87b1eb50bc3842d305b21f7c9eec7ce7a`.

This establishes the first **native observed relevant action** from retained
typed events, independently of archive/list order. It does not establish server
dispatch chronology, change the failed host result, or rewrite the original
`order_unobservable` receipts/audits. The current generic receipt extractor
deliberately omits untrusted sequence fields and does not yet import this
validated native notification counter. Any future normalized receipt change
must preserve that trust boundary rather than trusting arbitrary nested fields.
No provider, model/candidate change, or additional runtime correction was used
for this offline proof.

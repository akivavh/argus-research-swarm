# Offline capacity and new method defaults

This slice starts at `344b6fcd8da21628916b804753eacab6f74dbacd`. It extends
the existing profile/template versioning and capacity benchmark path. It does
not activate profiles, run a real workload, calibrate a live registry, or
establish runtime X availability. Host follow-up and native action-order
observability belong to separate slices.

## Existing mechanisms and the narrow change

The [mechanism and alternative inventory](evidence-and-alternatives.md) already
compares native Grok/xAI tools and maintained research implementations. This
slice reuses Argus's immutable profile registry, semantic template versions,
exact native tool grants, provider trace decoder, recognized X-variant parser,
and retained benchmark evidence. It adds no framework, provider, tar reader,
model selection, native build, or calibration loop.

The two observed gaps were local: new profile defaults ignored the resolved
plan, and the capacity validator accepted only v1 while its command audit
expected X permission. Relabeling old methods or packs would invalidate their
identities and overstate their evidence. Editing the historical renderer would
also change the roster digest used by old template replays. Versioned defaults
and selecting the exact existing contract avoid those changes.

## Identity and compatibility

- Built-in `0.1.0` methods remain available explicitly and retain their original
  content hashes, web-only tool requirements, and qualification metadata. Pack
  version `1` remains byte-identical. New default methods use `0.2.0`, and new
  held-out packs use version `2`; their qualification remains empty. Web-first
  and parallel variants have different profile and pack identities.
- New templates carry `profile_defaults_version: 2`. Their generated profiles
  use `1.1.0` and include the full semantic parameter digest in the ID. The plan
  and member policy are resolved before choosing default tools: X-led defaults
  list XSearch first; web-first defaults retain WebSearch/WebFetch. Explicit
  `required_tools`, including an empty list, remain explicit requirements.
- Templates without the marker retain the historical `1.0.0` renderer, including
  its IDs and content hashes. Saving changed template content creates the next
  semantic version; it does not replace an existing version. Selected/stored
  profiles and their qualifications are never rewritten.
- Historical public JSON schemas are unchanged. No schema file blocks this
  extension: profile and template versions are already data identities, and
  capacity configuration already carries an exact tool-contract object.

Pinned compatibility checks retain these old built-in content hashes:

| Method | Historical content SHA-256 |
|---|---|
| `evidence-study-design-reviewer@0.1.0` | `e81002a0725663b6b976066ae7cbce22e206e0be1c5f44c968519440faf7ff8b` |
| `evidence-effect-size-analyst@0.1.0` | `34e4c2d0d9567bc04e03d0e5a3b5d8a0b30c13582f6d07d8e2a48625559cec3d` |

## Selected capacity contract and evidence

The only accepted objects remain exact and ordered:

```json
{"version":"web-tools.v1","allowed_tools":["WebSearch","WebFetch"]}
{"version":"web-tools.v2","allowed_tools":["WebSearch","WebFetch","XSearch"]}
```

Null/non-object values, unknown versions, extra fields/tools, reordered lists and version/list mismatches
fail validation. Config and workload hashes still bind the pack, level evidence
and profile. A v1 invocation explicitly selects `web_first`, narrows its native
tool set to WebSearch/WebFetch, and denies XSearch. A v2 invocation selects
`x_first` and the three-tool grant. Accepting v2 does not widen a v1 invocation.
Both still use the pinned model and existing authorization/isolation boundary.
For v2 the capacity adapter reuses the service's existing pure artifact-binding
validator, without constructing a service, to cross-check authorization,
session, model and null-grant identity against the receipt. The authorized tool
set must equal the selected three-tool grant. The producer's sorted tool order
is accepted; extra or missing permissions are not. The historical v1 validation
scope is unchanged.

A successful v2 level additionally requires the exact session-prefixed native
metadata, history and updates members. A recognized X call must be present in
typed history and a completed, wrapped ACP update, matching the normalized
receipt's call ID and argument/result hashes. It also requires captured WebFetch
bytes bound to its native assistant call, tool result and completed ACP update.
Those bytes are
retained with path/hash/size references and rechecked when the profile is read.
The original native trace has its own retained reference tied to the receipt's
trace digest; read-back rejects changes to either the trace or captured bytes.
The captured bytes' SHA-256 must also equal the native `artifact_sha256` already
recorded in the receipt, so changing the returned artifact cannot manufacture a
different qualifying capture.
Metadata session identity and timestamps, update method/session/timestamps, and
separate history/update roles are checked. WebFetch completion `rawOutput` must
be the demonstrated native string format and have the same canonical result
hash as history, receipt and capture binding. A receipt with `observed` status
qualifies only with that independent native completion; failed/error/denied
receipts, `isError`, missing completions and contradictory results do not qualify.
Worker prose, nested result objects, available aliases, tool lists and the pack
declaration cannot substitute for those observations. Unsupported or missing
native evidence leaves the benchmark uncalibrated.
The native X record proves the completed call, variant and arguments; its lack
of retained findings never becomes a claim that posts were captured or verified.

This corroboration reuses the existing trace decoder and known native record
shapes. It does not establish first action, first internal backend turn, or
parallel ordering. Existing preflight `available_tools` continues to prove only
WebSearch/WebFetch; it is not expanded to X by this slice. A synthetic successful
test is not proof of real X access or a real profile qualification. Historical
v1 capacity/qualification remains evidence under its original web scope.

## Offline verification and remaining boundary

Tests were written before the implementation. Initial reds include the actual
wrong default tool list, rejection of the exact v2 contract, and overwriting an
explicit empty requirement; missing new API symbols are recorded separately
from behavioral failures in the retained local logs. Focused tests also pin old
profile/pack hashes, old template rendering/replay, distinct new identities,
exact commands, all recognized X variants, missing/unknown/mismatched evidence,
and captured-byte drift.

The first complete gate passed with 1652 collected tests at
`2026-11-03T06:10:01.967144Z`. Subsequent review added a real red reproducing
acceptance of a changed raw trace on profile read-back. The trace reference
correction and that additional test form the later cut; the 1652 receipt is
retained as an earlier result, not the final verification for the changed code.

The next gate passed with 1653 collected tests at
`2026-11-03T06:19:33.548872Z`. A subsequent strict-type control measured ten
invalid contract values and found that null was incorrectly interpreted as the
internal default contract. A new red reproduced that acceptance (one failed,
nine passed); validating the pack's contract as an object before selecting it
corrected the gap. The later focused group passes all 29 new tests. The 1653
receipt is also retained as an intermediate result, not the final cut.

The focused pre-correction group passed 126 tests with one inherited omission:
`tests/test_dynamic_runtime_store.py::test_archive_rejects_symlink` catches
`OSError` from `Path.symlink_to` and calls `pytest.skip`. The entire test file
matches base `344b6fcd`; no skip or condition was added. Its log retains no
underlying error number, so this result establishes only that symlink creation
was unavailable for that fixture. The later 25 new/default-contract tests pass.

The full capacity runner-to-Catalog-to-profile-read path is exercised with all
subprocess and network behavior injected. Its temporary successful profiles
are test fixtures only. No actual benchmark pack, model call, new manifest,
runtime registry or historical run is launched or changed.

The selected-contract implementation does not change
the controller's pre-existing generic concurrency selection. Consumers must
not present a historical v1 concurrency result as proof of X qualification;
cross-slice integration must preserve that distinction.

## Prior offline cut blocked by independent review

The prior gate passed with **1657 collected tests** at
`2026-11-03T06:29:10.832861Z`; the gate log is empty on success. This is the
base's 1628 tests plus 29 new tests, without removing or disabling tests. The
new focused group passed **29 tests in 2.04 seconds**. No native build or
external provider control was repeated.

That prior six-file source/test cut has review fingerprint
`e4fe7f2957ec976f2b9316a709e155f6bf3960687e3b31b5612446c158aad9c7`.
The complete source/test patch against the stated base has SHA-256
`846d9b41fd556e883101b7b076ef92102c91a65c4bf654fd123a7148bb5462b7`.
Forward application against a separate base index and reverse application
checks both passed. The local review manifest records physical SHA-256,
canonical LF SHA-256 and Git blob identity separately: the four existing source
files have physical CRLF endings, while the two new test files have LF endings.
These byte identities must not be interchanged. Independent review then proved
that the generic decoder lost member provenance: renaming the only JSON member
to `tool_results/remote-json-payload.json` still produced a calibrated profile.
The 1657 cut is retained but is not accepted as the corrected implementation.

The earlier 1652/1653 receipts, initial reds, trace-drift and null-contract reds,
focused logs and both earlier code-cut fingerprints remain retained locally
with distinct names. Runtime X access, real profile qualification, live
concurrency calibration, full issue acceptance and deployment remain
unestablished.

## Native provenance correction

The corrected path extracts only the existing bounded TAR-member block into
`mcp_readiness.read_native_export_members(raw, names, envelope, member_report=None)`.
The MCP auditor calls it with its original exact member names and partial-report
dictionary; its bounds, duplicate/path/link checks, current-turn checks,
PromptIdentityBound requirement and failure handling remain intact. Capacity
requests only `{session_id}/export_metadata.json`, `chat_history.jsonl` and
`updates.jsonl`. It adds no second archive reader and changes no provider code.

The pinned public native source establishes those paths and types:

- [Trace bundle and metadata](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-pager/src/trace_cmd.rs#L93).
- [Typed backend conversation items](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-sampling-types/src/conversation.rs#L301).
- [Timestamped update envelope](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/storage/mod.rs#L718).

These files were verified unchanged against the retained source pin. The new
positive fixtures use native JSONL and the actual
`{timestamp, method, params: {sessionId, update}}` wrapper. The prior generic
JSON-list fixture was not sufficient evidence of native layout compatibility.
Stock v2 does not acquire an events or PromptIdentityBound requirement, and no
ordering or internal-turn inference is added.

Real red controls reproduced both the renamed-member calibration and a second
gap: a changed WebFetch completion string, or a contradictory duplicate
completion, still calibrated when only its call ID/status were checked. The
correction binds the native completion's result hash without changing the
returned provider receipt. Unknown native result formats remain unverified.

The corrected focused group passed **140 tests in 17.53 seconds**, including
existing MCP audits/retries and legacy profile/template controls. A separate
before/after comparison against the base MCP implementation produced identical
complete reports in seven cases, including partial member reports on failure.
The existing default/version/hash scope is unchanged.

The native-provenance gate passed with **1688 collected tests** at
`2026-11-03T07:30:00.120480Z`. That receipt is retained separately as a result
before the later pack/authorization/artifact corrections. New v2 pack objectives
now reuse the same `first_action(member_plan(mode))` instruction as their
profiles: parallel requests both XSearch and WebSearch in the first research
turn, while the other modes retain their own first action. Three real red
controls preceded this alignment. It is an instruction contract, not evidence
that parallel order was observed or qualified.

Eight additional full-path red controls reproduced contradictory authorization
being accepted before the v2 binding correction. Another red changed only
returned `ProviderArtifact.raw_bytes` while leaving the native receipt digest
intact. The correction compares that existing digest rather than changing the
receipt or adding a capture format. After collecting these controls together,
the final focused group passed **159 tests in 16.61 seconds**. No earlier green
gate is substituted for verification of these later code changes.

All prior diffs, receipts and red logs remain separate; none is relabeled as
qualification or complete acceptance of issue #278.

## Corrected frozen cut

The complete gate passed with **1700 collected tests** at
`2026-11-03T07:53:20.123166Z`, with an empty success log. Collection is the base's
1628 tests plus 72 new controls; no test was removed or disabled. The corrected
focused group passed 159 tests in 16.61 seconds.

The seven source/test files have review fingerprint
`964bace052161d77db614de948604b06955be7a37ebb8bdc716b5e326eaab9bb`.
Their complete patch against base `344b6fcd` has SHA-256
`e2e9956311f3ce95cb7e47c94df2d6f8d7deeaaae5d6e0b38237b5bac537126e`.
Forward checking against a separate base index and reverse checking against
the working tree passed. The manifest distinguishes physical CRLF source
bytes, canonical LF SHA-256 and Git blob IDs. Tests and this document use LF.

The supervising independent reviewer reported five complete offline
adapter-to-file-to-Catalog controls on this same source fingerprint, exit 0 in
2.77 seconds: the native positive calibrated; renamed native members, changed
WebFetch completion content, missing authorized X and changed artifact bytes
were each uncalibrated with the first level failed and higher levels not run.
Socket connections were prohibited, and all seven physical hashes and Git blobs
matched before/after. This review receipt is reported separately from our test
logs; its raw transcript is not included in this cut. Neither the positive
fixture nor the review is a real X execution or profile qualification.

No commit, publication, activation, calibration, provider call, merge or issue
closure is part of this cut. The remaining issue-level integration and real
acceptance boundaries remain explicit.

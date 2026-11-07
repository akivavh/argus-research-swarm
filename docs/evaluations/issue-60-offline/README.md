# TEAM publication: offline repair for issue 60

Status: offline repair reviewed on PR 154's source revision
`b610809ee22916f4891e04f124627f97d0b7e0c1`; current-main integration is a separate check.
No external inference, new live research run, historical topic rerun, or default-mode
change is part of this repair. The TEAM-versus-PANEL experiment is incomplete.

## Failure and minimum change

The existing TEAM controller can finish while publication fails with
`KeyError: 'TEAM'`. The historical TEAM-1 receipt retained 193 ledger observations
but emitted no contract: both its full and subset compilation failed that way.
The original controller test stopped before the publication boundary. Adding
compilation to that test reproduces the same error before production changes.

The existing schema/validator/adapter registry is reused. Published schemas
1.0, 1.1 and 1.2 remain byte-identical. The new 1.3 schema differs from 1.2 only
in its version metadata and the three closed mode enums, which gain
`COORDINATED_TEAM`. Native TEAM publication selects 1.3 explicitly; SINGLE,
BATCHES and PANEL still compile to the global default 1.2. Mapping TEAM to PANEL
would hide the coordination trade, and changing the published 1.2 file would
change what historical documents mean.

This uses the maintained validator already installed by this project, rather
than introducing another framework. Official JSON Schema documents the
[closed enum mechanism](https://json-schema.org/understanding-json-schema/reference/enum);
python-jsonschema documents
[validation against a selected schema](https://python-jsonschema.readthedocs.io/en/stable/validate/).
Those references explain the mechanism; the repository's regression, artifact
hashes and actual validator results establish this repair's behavior.

The compiler binds the existing coverage board to `audit.input_artifacts` by
relative path and SHA-256. Its warning states that concurrent post order makes
TEAM non-reproducible. The receipt records the observed post count and number of
posting members. A post, a file's presence, or `team_topology.used=true` does not
prove that a worker read the board before searching. Missing, malformed or unsafe
board input cannot produce a TEAM contract; receipt diagnostics preserve the
problem without manufacturing a zero post count.

Only the native compiler-to-1.3 audit pair is registered. The finalization path
publishes the shared contract directly; it does not call a `research-result.v0`
adapter. A 1.3-to-legacy projection remains explicitly unsupported and raises
`unregistered_adapter`. The optional utility harness also continues to reject
TEAM: its experiment's route enum is unchanged. No compatibility with either
surface is implied by adding the native contract version.

## Verification and retained failures

[observations.json](observations.json) contains public counters and hashes;
the question, source URLs, local paths and historical report text are omitted.
The receipt-metadata regression's original failing output is retained in
[receipt-metadata-red.log](receipt-metadata-red.log) with local paths normalized.

- The original TEAM controller closure fails with `KeyError: TEAM` before the
  change. New publication tests also show the missing receipt board metadata.
- One early receipt fixture never reached the relevant assertion because it
  tried `QUEUED -> COMPLETED`; it was corrected to use the existing RUNNING
  transition. It is not counted as a behavior reproduction.
- The first implementation classified an absent file as invalid when its link
  check called `lstat`. It now identifies absence before inspecting links.
  The first receipt implementation also inserted board metadata before
  `ControllerResult.from_checkpoint`, which rejects that extra key. Metadata is
  attached after reconstruction. The targeted regressions then passed.
- An archive-path rejection initially escaped as `ArchiveError`. A regression
  reproduces it before translation to the existing publication error boundary.
- The targeted publication, legacy compiler, board and utility checks passed
  42/42. A later, separate service-boundary test passed and exercises the real
  Catalog, TEAM controller, `_finalize`, `read_artifact`, full artifact validation
  and `verify_run` with two retained synthetic observations. This is an offline
  ScriptedProvider fixture, not a live-provider acceptance run.
- Three compiler inputs were frozen before the repair. Recompiling exactly
  those inputs after the change produces identical contract bytes for SINGLE,
  BATCHES and PANEL, all still version 1.2.

## Historical replay and its service-copy limit

The replay uses a separate copy of historical TEAM-1
`rs_01M27W4GYTMVR1ZBJ3PCFNQBKZ`. Its seal is anchored to the digest recorded in
the original catalog, then all 740 inventoried files are verified on the copy.
The original and verified copy are not rewritten. The native publication
function, with artifact verification enabled, now emits a **full 1.3 contract**:
193 ledger observations, 193 published observations and zero omissions.
Publishing observations does not mean adopting all of them as factual claims.
No discovery, source content, claim text or epistemic disposition is improved
by this replay.

The board remains the original 1,913 bytes, four posts by three members, SHA-256
`04cc6d89b00dac93a002b99557d9d630c2ef468ad511c89d357a7155f6b949f6`.
The verified input payload hash is
`bba52792339d82a18edf87201702af9f707b193012d7d540f4a59739a9eb6b87`.
The derived contract is written separately: the original seal binds historical
inputs, not the new 1.3 document. The verified copy still passes its original
seal after publication.

A separate attempt to finalize the historical payload inside a new temporary
catalog was correctly sealed FAILED with `PROVIDER_ARTIFACT_OUTSIDE_ARCHIVE`:
historical provider receipts retain absolute paths to their original archive.
The indexer also requires exact equality with the captured `receipt.json`.
Neither the indexer nor those captures was rewritten to make this experiment
pass. Two earlier setup attempts created no run because the isolation environment
was missing; setting the unrelated test-mode flag did not satisfy that boundary.
The successful new service fixture uses the existing temporary-isolation and
empty-auth-reference pattern, with no CLI dispatch.

The historical full compiler replay and the new full service fixture are
different checks. Together they exercise the repaired publication boundary;
they do not complete the two-repetition TEAM-versus-PANEL comparison, prove a
benefit from coordination, or authorize merging the mode.

## Full gate on the old PR branch

The full gate collected 1,110 tests and blocked on the single inherited
`test_corpus_map::test_real_corpus_surfaces_over_ceiling_units_without_splitting_them`.
The isolated case also fails: its external mutable corpus currently produces an
empty `over_ceiling` list. This is the obsolete fixture already replaced on main
by [PR 290](https://github.com/akivavh/argus-research-swarm/pull/290), associated with
issue 279. After the failure, only that accredited test-file patch was reused
from `539baf800a88594e5c628d24d93b82ed5ec9fd61`. Its Git blob matches exactly
(`26a8921325f22cde2e3bbeef750bf79950642aff`); the Windows working copy uses CRLF
where the Git blob uses LF. The formerly failing case then passed. No other
current-main change was imported into this old branch.

[gate-receipt.json](gate-receipt.json) retains the first `passed=false`. The gate command
returned exit code zero while emitting `decision:block`; the receipt and decision,
not the shell exit code, determine the result. No skip, xfail, collection decrease
acceptance or gate bypass was introduced. The final gate after this exact
dependency port is recorded separately. Review and integration with current main
remain required before treating this branch as mergeable.

[final-gate-receipt.json](final-gate-receipt.json) retains the first review cut's green result:
1,110 collected, `passed=true` at `2026-11-03T04:06:54.281549Z`, command exit zero
and empty gate output. The earlier blocked result remains retained above.
[review-cut.v1.json](review-cut.v1.json) retains that cut's original manifest.
The current [review-cut.json](review-cut.json) lists the latest uncommitted
working-file hashes and Git blob identities; neither claims integration or publication.

## Corrections from independent review

The first green suite did not cover two additional publication holes. A valid
TEAM 1.3 document could bypass `run_adapter` by calling the public
`project_research_result_v0` function directly; it returned a legacy result with
the global 1.2 audit label. The public function now checks the same registered
source/target pair before projecting. No 1.3 legacy adapter was added. Positive
projections of valid 1.0, 1.1 and 1.2 fixtures still pass without input mutation.

The board snapshot also accepted rows that the producer cannot store, including
only `member_id`, a list-valued finding, or an invalid timestamp. Producer,
reader and snapshot now share pure validation of the stored `post_coverage`
format: required text fields, exactly one locator, timezone-bearing ISO
timestamp, the existing 240-character field checks and 200-entry cap. No lexical
instruction filter, new protocol or new limit was introduced.

An invalid board prevents TEAM contract export. The service retains its exact
bytes and both useful ledger observations in the controlled negative fixture,
records `TEAM_BOARD_INVALID`, publishes no asserted post/member counts, and does
not affirm board use. Its archive still passes `verify_run`. Valid rows generated
by `post_coverage` remain accepted. The historical full replay still publishes
193 observations and produces the same contract bytes when both files use the
same Windows text-writing convention; an initial LF-versus-CRLF comparison was
diagnosed separately and is not a behavior failure.

The new checks first produced 14 failing assertions and four passing controls
across these two findings; after correction the focused group passes 61/61.
These are assertion counts, not independent-defect counts.
[review-corrections.json](review-corrections.json) records the observed controls.
The 1.0/1.1/1.2 schemas and exact PR 290 dependency remain unchanged. The next
full gate uses the frozen code files in
[code-review-fingerprint.v2.json](code-review-fingerprint.v2.json).

The post-review [gate receipt](review2-gate-receipt.json) is green:
1,128 collected, `passed=true` at `2026-11-03T04:37:01.206430Z`, exit zero and
empty output. All ten frozen code-file hashes matched before and after that
gate. Independent re-review is still required before commit or publication.

The independent [read-back](independent-readback.json) subsequently verified all
19 reviewed files, their Git blob identities, the ten-file code fingerprint,
the two corrections and the 1,128-test gate. Its 18 focused checks passed with
12 deselected, no source changes and no remaining blocker for those two findings.
[review-cut.v2.json](review-cut.v2.json) retains that reviewed manifest exactly.
This permits a local repair commit and integration check; it does not establish
the live coordination experiment or publish the mode.

## Integration with current main

The reviewed repair was committed locally as
`99f7aea14a29ca7071f9028395bf2a334d652e06` (`Refs #60`). Main at
`3dd2a897d4414aa1772880549b914365bc6627ed` was then merged without an automatic
commit. All six conflicted files were inspected and resolved individually.
Main's contract-module migration is preserved: the implementation and 1.3
registrations now live in `research_swarm/shared_research_contract.py`, while
the checkout `scripts` module stays the existing alias. The existing wheel
schema-directory inclusion packages 1.3 without duplicating the implementation.

Integration exposed one test import of a private helper through the old alias;
the same assertion now uses the canonical validator. It also exposed board
member environment metadata reaching PANEL/BATCHES. Two behavioral negatives
reproduced that leak, and the existing host-resolved topology now limits the
member variable to TEAM. The positive TEAM control remains valid. AUTO plus an
explicit CLIENT_SELECTED TEAM roster keeps the host's opt-in and the original
AUTO request, including its mode-resolution receipt; no API was widened.

The comparable collection inventory retains all 1,470 main cases and adds 59,
with none missing. Existing assertion expressions in the three modified main
test files are retained. Main's governance, lockfile and historical schemas are
unchanged relative to that main revision. A focused integration group passes
136/136. That integration cut's wheel contains the canonical module and 1.3 schema; an isolated
import from its unpacked layout resolves and validates that schema while keeping
the 1.2 default. That package check establishes the unchanged schema-inclusion
mechanism; the later trace-authorization source changes are bound separately below.

The [integrated gate](integration-gate-receipt.json) is green: 1,529 collected,
`passed=true` at `2026-11-03T05:33:52.754165Z`, exit zero and empty output.
The 24 files in [the integration fingerprint](code-review-fingerprint.v3.json)
remain unchanged through the gate.
[Integration observations](integration-main-3dd2a897.json) retain the details.
The merge remains uncommitted for review; the pull request remains a draft.
No live provider, new pilot, publication or issue closure follows from this check.

## Trace authorization review

The integrated TEAM classifier accepted the same board event under PANEL and
BATCHES and silently returned an empty research receipt. This was reproduced
through `GrokCLIProvider.invoke`, using injected runners and a native trace,
before correction. The trace helpers now default to no board permission.
Invocation grants come from both the host's resolved TEAM topology and its
sealed isolation allowlist, independently of request or trace content. AUTO
still works when an explicit TEAM roster supplies that resolved topology.

Recovery does not invent a current invocation for `reconcile(session_id,
trace_dir)`. For the older binding format, exact board permissions must appear
in the retained host command, whose bytes match `receipt.command_sha256`.
The receipt must also bind the trace, physical attempt, session and native
preflight. The archive indexer's existing identity/null-grant validator is
reused without constructing a service. No new binding schema or signature
format was introduced.

Historical native isolation v1 captures retain configuration and inspection
hashes and an inventory count, rather than the server names or TOML. Compatibility is
therefore limited to that producer's two-server TEAM configuration: native
preparation has only the paper-search configuration or paper-search plus
team-board, and its PASS validator rejects unexpected or missing servers.
Recovery requires the internally sealed native v1 PASS capture of that set,
the exact command grants, and all receipt/identity checks together. A count by
itself proves neither server identity nor board use. Trust comes from the host
validator's contract bound to the exact grant; the server is not reconstructed
from a number. Other schema versions and contradictory capture combinations
reject explicitly; no board-read count is inferred.

The native capture must also retain a valid configuration SHA-256 inside its
internally sealed body. Missing or malformed configuration hashes reject even
when a synthetic fixture recomputes the other internal seals consistently.
The historical TOML is not reconstructed: trust remains in the native host
validator's attestation, bound to the exact grant and attempt records.

The same provider rejects PANEL/BATCHES even with a TEAM isolation context,
and TEAM with a non-TEAM context. Changed or missing command, binding,
authorization, receipt, session and hashes also reject. Only `post_coverage`
and `read_board` remain eligible; extra actions and foreign servers reject.
The first authorization correction produced seven failing assertions and five
passing controls. Its 1,545-test green gate and code fingerprint are retained
as an intermediate cut, before the additional binding requirements.

The trace group passed 38 checks before the final configuration-hash controls;
those controls first produced two behavioral failures, then four focused checks
passed after the minimal correction. The 205 provider, tool-policy,
isolation, topology and publication compatibility checks also pass. A selected
historical TEAM attempt was read from an exact nine-file copy with an absent
executable and forbidden runners: 30 research receipts were recovered, no CLI
call occurred, and input hashes remained unchanged. These are retained trace
receipts, not new research or evidence of board reads. The normalized
[historical read-back](trace-auth-historical-positive.json) contains only
hashes and counters. Existing terminal get/read/verify paths remain independent
of operational reconciliation and the installed binary.

The local import of the archive indexer's static validator is intentional and
does not instantiate a service. A cold standalone process first imported only
the provider (the service module was still unloaded), then recovered the same
historical attempt with the binary and runners unavailable; no import cycle or
live CLI call occurred.

The [collection comparison](trace-auth-final-inventory.json) retains every
main case and both previous cuts. The final source files are frozen in
[the trace authorization fingerprint](code-review-fingerprint.v6.json).
The [final gate](trace-auth-final-gate-receipt.json) is green: 1,569 collected,
`passed=true` at `2026-11-03T06:42:51.603859Z`, exit zero and empty output.
All 25 frozen code-file hashes match before and after this gate. Its collection
includes the complete 40-case trace group; no main or previous-cut cases are
missing. The [normalized review record](trace-authorization-review.json)
separates the failed observations, intermediate cuts, final checks and limits.
The pending merge and draft PR still require independent review before
publication; no effectiveness or spend-admission criterion follows from this
offline repair.

## Integration with main 08663792

The next integration retains main `08663792df65f7ffff71e9f7d5b7ff13646afc5a`
and the TEAM branch `4a2de2d5ad9f8c51eb8f073c8428575137d92297`. Their single
text conflict is in the worker prompt: TEAM's board instructions and main's
single-root adjudication rule must both survive. A new composition regression
first fails on the old TEAM branch, then passes with both instructions retained.

Prompt review also reproduces contradictory first-action instructions in the
normal, retry and short-resume TEAM paths. The generic directive demands a
research call first while TEAM requires a board read before searching. All three
new cases fail before correction. TEAM web prompts now put coordination first
and explicitly scope the following first-action directives to the first research
operation after that board read. The short-resume path keeps the same ordering
and the rooted adjudication instruction. This changes prompt guidance, not tool
permissions, board validation, receipt eligibility or the research search plan.

The focused group covers 230 cases. Its first run passes 223; seven publication
fixtures cannot create a 262-character temporary path on Windows. Those seven
alone pass with a shorter temporary root and unchanged source. The original path
failures remain retained. No test is skipped or removed. Eight common
PANEL/BATCHES prompt renderings (normal, retry, resume and frozen) also remain
byte-identical to main in the offline comparison; this is a bounded fixture check.

The existing host-owned stdio board and installed JSON Schema validator remain
the reused implementation. The separate retained native/PANEL/bridge comparison
in [issue 173](https://github.com/akivavh/argus-research-swarm/issues/173#issuecomment-6691677576)
keeps its experimental scope and delivery limitations. No new framework or
dependency is introduced by this integration. Complete locked Windows/Linux
checks and the new registered TEAM/PANEL comparison remain pending; prompt tests
do not establish actual board reads or coordination effectiveness.

### Per-run homes under one isolation base

Preparing the controlled comparison exposed another TEAM boundary: its sealed
configuration pins an absolute board path, while the automatic provider reused
one literal isolation home. A TEAM run after PANEL, or a second TEAM run with a
different board, therefore attempted to change an immutable config. Two native
filesystem-preparation regressions reproduce the refusal without launching Grok.
An earlier fixture used the wrong private helper name; that setup failure is
retained separately and is not counted as a behavior reproduction.

The provider now derives a deterministic TEAM subhome from the host-owned board
path inside the configured isolation base. PANEL/BATCHES keep the original base
home. A different board gets a distinct home; the same board reuses its exact
config. The existing write-once guard stays enforced. Both new cases and the
existing prompt/readiness/isolation controls pass (42 cases). The next complete
platform checks and matched comparison must bind this additional source change.

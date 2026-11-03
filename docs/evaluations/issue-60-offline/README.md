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

# Durable receipt recovery: offline validation

Refs #101. This is evidence for the recovery portion of PR157, not completion
of the broader issue. The original feature commits remain in history. They
were merged over main `3dd2a897d4414aa1772880549b914365bc6627ed`; the resource
limit correction is `f4b7f68378f3ebcb2bf4bae47ec60a9711fff154`.

## Change and reused mechanisms

A checkpoint can still say RUNNING after the CLI has durably written a
completed stdout, terminal record and receipt. Main blocks this case as
AMBIGUOUS. PR157 first attempts adoption from those archived bytes, then keeps
the existing AMBIGUOUS fallback if any proof is missing or inconsistent.

The reader reuses the existing trace parser, artifact reconstruction,
retention, stage/merge and usage-accounting paths. It validates archive scope,
run/attempt/session identity, model, invocation digests, terminal state,
preflight, tool contract and `end_turn`. Hashing and parsing consume the same
bytes. Absolute paths in old receipts cannot redirect reads outside the copy.
Every declared retrieved source must have a reconstructed trace artifact.
Partial staging failures retain the existing rollback behavior.

The refresh forwards the provider's configured `ResourceEnvelope` into both
trace reading and artifact reconstruction. It introduces no replacement
parser, resource policy, provider retry or live fetch.

## Tests before and after the correction

The new parameterized regression covers five independent limits: compressed
trace bytes, uncompressed bytes, member count, member bytes and artifact bytes.
For each limit, the actual input size is accepted and a limit one unit below
it rejects adoption without mutating attempt/stage/receipt/accounting state.

- Before forwarding the configured envelope: **5 failed, 5 passed**. All five
  tighter limits were incorrectly bypassed.
- Afterward, durable adoption plus checkpoint recovery tests: **29 passed**.
- Final full suite on CPython 3.13.15: **1482 passed, 12 skipped in 344.45s**,
  native pytest exit 0. The unchanged gate recorded `passed: true`, collected
  1494, at `2026-11-03T13:49:05.776985Z`.

The gate ran once with no narrowed selection or timeout changes. Its existing
subprocess result was copied to logs without changing arguments, output,
return value or the gate's decision. The frozen source hashes were unchanged
during the run. [evidence.json](evidence.json) includes source/log digests and
the gate receipt; [suite.stdout.txt](suite.stdout.txt) retains the full summary.
No test was deleted, skipped or marked xfail by this change.

## Native archive replay and tamper control

The input was a byte-identical copy of intact native archive
`rs_01M6ED515M4Y8R2PWK866GMQMX`: 463 files, of which 461 were checked by archive
verification. Its seal matched the read-only catalog anchor:
`a0b5301336b9f6d6b48dc459c8c41ef75b6bb63a591bd663cf6f75825e974a38`.
No engine identity, receipt, binding or digest was rewritten.

The replay constructed an explicit in-memory interruption cut from the native
sealed payload: original request, roster/profile bindings, seed sources and
attempt identity, with the selected attempt RUNNING and its returned ledger
not yet incorporated. Derived replay directories reused unchanged native
provider bytes and started retention empty, representing interruption after
CLI completion and before host retention. The intact sealed copy was retained
separately. This tests controller recovery and ledger merge; it is not a
complete service restart, publication or reseal.

For `attempt:branch:roster:primary:2`:

- The loader reconstructed **18 artifacts, 19 sources and 16 claims**.
- Main's actual controller, loaded from the stated base commit, produced
  **AMBIGUOUS/BLOCKED** on the equivalent cut.
- The candidate produced **COMPLETED/staged**, then merged **16 claims and 16
  retrieved evidence packets** with 18 retained artifacts. It made **zero
  provider invocations** and zero reconciliation calls.
- Restoring the checkpoint twice did not duplicate receipts or usage. The
  original receipt's 1,047,022 tokens were counted once; this was historical
  accounting, not new spending.
- Adding one trailing ASCII space to a second copy's stdout, leaving its
  receipt intact, made the loader reject it and recovery return
  **AMBIGUOUS/BLOCKED**. No provider invocation occurred.
- Full source/copy file inventories matched their pre-replay values afterward.

**Evidence limit:** these are provider-extracted trace texts, not restored
historical host HTTP responses. The replay yielded **zero adopt-eligible
packets**. Exact-citation and support guards stayed enforced; no successful
adoption of an assertion is claimed. The synthetic trace fixture independently
tests the eligible packet path. This native replay demonstrates nonempty
retrieved-data recovery and conservative rejection, not complete historical
evidence restoration or resolution of #101.

Qualification results are retained in the evidence manifest. An earlier intact
archive's five completed attempts were rejected because declared retrieved
sources lacked matching trace artifacts, including material/local aliases.
The second archive's community attempt recovered 27 claims and 25 artifacts,
but had no literal claim quotes in its extracted trace texts. It is separate
from the primary attempt's 18 artifacts and 16 claims above.

The original positive replay assertion, `result.claims and result.evidence
and eligible`, failed three times: initial community execution, community
execution with diagnostics, and primary execution. All three returned exit 1.
The instrumented community result was 27 claims/27 packets/0 eligible; the
primary result was 16/16/0. Those red results are retained in the manifest.
The final driver's exit 0 follows an explicit **change of scope and oracle**:
nonempty retrieved records, eligible count exactly zero, and no adopt packet.
The original positive criterion did not pass. This is not a red-to-green
runtime repair or proof of no lost evidence support. No runtime code,
production assertion, test or citation rule was loosened between those replays.
The old empty #101 export was not reconstructed or used as this validation.

## Actual interrupted attempt: offline controller replay

On 2026-11-06, `rs_01M6S1XW2N9J0GNQDH7S28FNWC` reached a real process exit
after the CLI had written its completed receipt and trace, while the saved
checkpoint still held the attempt RUNNING without staged results. The external
observer compared a Windows virtual-environment launcher PID with the actual
worker PID, failed its identity assertion and requested cooperative cancellation.
It never restarted the service. That original case remains a failed control;
its checkpoint, stop request, receipt, error and all 70 files are preserved.
A separate zero-provider probe verified live launcher/child ownership through
independent process records and rejected a foreign worker. It does not prove
the original processes' historical parentage after their exit.

Fresh copies replayed the byte-identical actual pre-stop checkpoint
(`4326558155a31689dd713d319832630183066e544492e10e9e20fc0db71db93f`).
These direct controller calls intentionally exclude the later cancellation;
they do not establish original service recovery, publication or resealing.
Provider invocation, reconciliation, network and process dispatch were blocked.
An independent service copy retained the stop and ended CANCELLED with a valid
seal, rather than silently clearing it.

The controller replay exposed two recovery defects:

1. Grok's exported trace held a preview, while the host had already retained
   the full HTTP response. Reconstructing the preview collided with the existing
   source bytes. Recovery now reuses the existing hash-chained `tool_called`
   and `source_retrieved` records, correlated to the attempt, session, trace,
   native call/result and receipt. Raw and canonical paths, sizes and digests
   must match within the archive and configured artifact envelope. The same
   journal byte snapshot is hashed and parsed; no response is fetched again.
2. Durable adoption populated the retained artifact list, but `execute` passed
   its earlier empty index to citation binding. Instrumentation measured four
   retained records and zero indexed records. Recovery now refreshes that index
   before merging. The execute-level regression failed on missing eligible
   packets before this correction, then passed without changing citation rules.

The corrected fresh-copy replay retained four artifacts and merged three
claims/packets. Two packets meet the unchanged adopt-eligibility predicate;
the third remains unsupported. The original quotes, heading/URL locators and
source scopes were not edited. The selected receipt's **222,457 tokens** were
counted once and stayed unchanged on terminal re-entry. These are historical
receipt accounting, not new provider usage by the replay. No provider or
reconciliation call occurred, and the network/process guards were not triggered.
The original strong service-publication oracle remains false.

## Cross-client CI diagnostic

The original PR302 Windows failure was at the pre-tamper `verify_run.valid`
assertion in [run 41632694426, job 125906000052](https://github.com/akivavh/argus-research-swarm/actions/runs/41632694426/job/125906000052).
It did not record the underlying verification errors. The same head also had
a successful Windows job. The cause remains **unknown**.

The test now retains complete verification results and, when a diagnostic
directory is explicitly configured, the final status, read-only catalog row
and a hashed archive/checkpoint snapshot before the strict assertion and
before deliberate tamper. The snapshot is explicitly marked non-atomic.
All 29 original assertion predicates are AST-identical; the deliberate tamper
and its strict failure assertions remain unchanged.

A focused attempt first stopped earlier on a profile-selection rename under
long temporary paths (`SPECIALIST_PROFILE_ARCHIVE_FAILED`, WinError 3); it
never reached the CI assertion. Changing only temporary locations allowed the
bounded reproduction to finish: **1 passed in 9.30s**. Before tamper,
verification was valid/sealed, errors empty, seal MATCHED, 22 files checked;
after tamper, the exact report hash and size mismatches were present. The
required final full suite also retained those complete before/after results.
Both appear in the manifest. There was no CI rerun loop, timeout increase or
claim of a flaky-test repair.

The original PR157 CI failures predated this refresh and never entered a
runner: four jobs had zero steps and billing/spending-admission annotations.
They were not test failures. This does not substitute for CI on the refreshed
head; its current checks must be read separately.

## Remaining boundary

PR157 remains a draft and #101 remains open. The earlier replay and the new
offline controls do not resume paused research, spend provider quota,
reconstruct an empty export, activate native hooks, change AGENTS, or prove a
complete recovered service publication. The separately identified actual
interruption control did make a new provider attempt and failed as described above.
Raw native archives, checkpoint cuts and diagnostic packets remain private;
the public manifest contains counts, decisions, hashes and safe verification
results, without local filesystem paths or research content.

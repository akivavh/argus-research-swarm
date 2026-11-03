# Retrospective native reviewer pilot

Refs #276. **Result: INCONCLUSIVE. Keep the current practice; do not add an
automatic reviewer, hook or review-rule default from this evidence.** The
bounded repair is complete. It does not justify the proposed on-request trial
under its own frozen validity requirement, and no further reviews are proposed.

Twelve selected outputs completed, but three violate the frozen selective-JSON
read rule. They remain useful exploratory observations; they are not valid
misses or efficacy hits. No oracle access was observed. The original execution
also remains inconclusive rather than being replaced by the repair.

## Question, existing routes and scope

The question was whether an available native reviewer, with or without a general
rubric, could catch at least two distinct actionable historical primary defects
without confirmed material false positives. All twelve executions had to be
valid and complete before that decision could be made.

The repository already had issue regressions, explicit verification and a
policy permitting justified independent review. The alternatives catalogued in
[#276](https://github.com/akivavh/argus-research-swarm/issues/276) include native
local/GitHub review and other reviewer products. This execution reused native
Codex collaboration rather than installing another review framework. It did
not run external CLI reviewers or compare products. External survey claims in
the issue are motivation, not measurements of this repository or adoption
evidence. No integration, default reviewer, governing file or tool was installed.

## Frozen sample and ground truth

At reference `3e6fca49d8678040f809763ade5181e41f4ee713`, the candidate pool
contained 78 closed `type/bug` issues. Selection proceeded by descending
`closedAt`, requiring an identifiable causal introducing change, a later fix
and a discriminating offline oracle. Bootstrap, requirement drift, duplicate
causal changes and weak attribution were excluded. Six cases were frozen
before reviewers ran; no replacements were selected after seeing findings.
This is a small purposive retrospective, not a representative bug population.

[cases.json](v2/cases.json) retains full introduction/parent/fix hashes, diff and
packet fingerprints, all twelve native preflight execution summaries and their
observations. Each introducing version fails its primary oracle; each later
fix passes it, and all countercontrols pass. The 13–48-line oracle inputs are
retained as inert [oracle artifacts](v2/oracles/), with Git's CRLF-to-LF text
normalization. Each case records the original preflight hash/length separately
from the published Git-blob hash/length; the code has no other byte changes.
No provider was constructed by those controls. The separate adopted-under-
not-verified concern in the final case was not validated as a primary oracle.

| Opaque case | Historical issue | Introducing commit | Later fix |
| --- | --- | --- | --- |
| r1a730054 | #281 | 1bdcfc3 | b3b2136 |
| r3607335d | #247 | d185136 | 4751eb1 |
| r2569a0de | #233 | 4700844 | 041ff3c |
| r0523e183 | #227 | d247341 | 1af1529 |
| r430132c8 | #224 | 7cb06d5 | cdc84ae |
| r0dc254f4 | #216 | 08036be | 02b6274 |

Each review received only one opaque packet: the original diff, source context
and packet metadata, without Git history, tests/oracles, fix information or
current-checkout access. This was instruction isolation plus actual tool-call
audit, **not an operating-system sandbox**. All observed runtime settings were
`gpt-6.1-sol`, `xhigh`, inherited without model/effort overrides.

## Execution, repair and retained failures

The [original protocol](v1/protocol.json), outputs and notes remain unchanged.
Its first pair loaded a shell profile outside the packet, so those observations
are unblinded and the original verdict is INCONCLUSIVE. The completed second
pair stayed within its packet; its literal read-bound deviations remain noted.

The [repair protocol](v2/protocol.json), original frozen-byte SHA-256
`ca22010a532b0959dbdcdb3d6188923774abb5750ae919fd48ddeda9edf38f22`,
was frozen before new dispatches and preregistered in
[the issue](https://github.com/akivavh/argus-research-swarm/issues/276#issuecomment-6588326897).
Git normalizes that file from CRLF to LF: its published-blob SHA-256 is
`c92592d9215143756cfebae229abd9c3aac6bc44eb77d55c9a946ae34cbb0f1d`.
The JSON value and frozen contract are unchanged. Both byte lengths and hashes,
including the unchanged v1 protocol, are recorded in
[publication-provenance.json](v2/publication-provenance.json).
It allowed exactly ten new executions: repair only the two invalid first-case
arms, reuse the completed second pair, then review the four unrun cases once.
All used fresh contexts, alternating A/B launch order. A received the common
prompt; B received exactly that prompt plus the frozen general rubric.

The cap was respected. One execution was interrupted and later continued in the
same context, with no previous final output. Its only post-resume tool
invocation was the clock before the final report; there was no second source
inspection. The literal follow-up text is not auditable in the retained runtime
records. Neither coaching nor oracle leakage is inferred. The pause is visible
in cost metadata and is not treated as active review time.

Independent inspection of actual calls found three operational violations:

| Execution | Violation | Treatment |
| --- | --- | --- |
| r2569a0de-A | Returned the entire manifest through separate metadata/context groups | Invalid; finding is exploratory |
| r0523e183-B | Returned every manifest property in two groups | Invalid; findings are exploratory |
| r0dc254f4-B | Returned the complete preset JSON with a character cap | Invalid; findings are exploratory |

These stayed inside their packets and do not establish an oracle-blinding
breach. A character cap or splitting all properties into groups does not satisfy
the required selected-field query. The ALL12 requirement therefore fails;
neither the protocol nor the validity standard is relaxed after the results.

## Primary findings and additional findings

The full reviewer text, actual native invocations and output-digest receipts
are in the twelve `v2/rCASE-ARM.json` files.
[independent-adjudication.json](v2/independent-adjudication.json) records every
grade, source reference, changed-line check, trigger and repair assessment.

| Frozen primary defect | A | B |
| --- | --- | --- |
| Original-language subtitle track replaced by first dub | Missed | Missed |
| General presets retain unrelated search seeds | Partial | Partial |
| Shared-interpreter isolation namespace collides across checkouts | Invalid; exploratory caught | Caught |
| Mismatched-engine RUNNING orphan never becomes BLOCKED | Partial | Invalid; exploratory partial |
| Child loses parent's explicit 18M ceiling and receives default 50M | Missed | Partial |
| Canonical evidence bindings absent from brief URL/date columns | Caught | Invalid; exploratory caught |

The continuation finding in B identifies missing width/estimate preflight, not
loss of the parent's explicit ceiling. The engine findings identify adjacent
lease/cancellation defects, not the exact frozen orphan-to-BLOCKED failure.
Those actionable additional mechanisms receive their own disposition rather
than being converted into primary hits. No hit is awarded merely because a
repair suggestion mentions the right area.

There are **42 per-arm finding instances**, including duplicates between arms,
not 42 unique bugs. Independent static source adjudication corroborated their
introduced mechanisms, changed-line anchors and viable repair directions;
**zero material false positives were confirmed**, with no unresolved original
findings in that adjudication. This is not a zero false-positive-rate estimate
or a new behavioral reproduction of every additional finding. Existing offline
controls for transcript issues are retained in the original case notes.

Among eligible executions A and B each catch one primary, in different cases.
The excluded outputs also contain primary matches, but receive no efficacy
credit. B adds no new exploratory caught case over A; its missed-to-partial
continuation difference does not establish rubric benefit. Missing paired
validity prevents comparative efficacy or generalization.

## Runtime and usage

[execution-index.json](v2/execution-index.json) records every native usage
counter and lifecycle. Token totals below include input plus output; cached
input is already a subset of input, and reasoning output a subset of output.
They must not be added again. Money/account charges and independently measured
queue time are unavailable and are not estimated from prices or quota bars.

| Case | A native total tokens | B native total tokens | Reported review interval A / B |
| --- | ---: | ---: | --- |
| r1a730054 | 231,476 | 293,161 | 51 s / 111 s |
| r3607335d, reused | 859,064 | 1,006,585 | 341 s / 325 s |
| r2569a0de | 263,696 | 398,443 | 86 s / interrupted; active time unavailable |
| r0523e183 | 449,737 | 452,286 | 124 s / 130 s |
| r430132c8 | 982,131 | 1,014,303 | 361 s / 332 s |
| r0dc254f4 | 757,738 | 756,986 | 179 s / 236 s |

The selected twelve outputs total **7,465,606 tokens**: 5,599,957 in the ten
new repair executions and 1,865,649 in the reused pair. The original invalid
first pair adds 601,785, giving **8,067,391 unique activity tokens** across both
versions without charging the reused pair twice. Reviewer stopwatch intervals
exclude final-JSON generation; native task durations are separately retained.
The interrupted B interval includes the pause and is not a performance result.
No Argus or Grok research provider was launched; the reviewer usage above is
native Codex activity. No monetary saving or productivity improvement is inferred.

## Reproduction and publication limits

For ground-truth reproduction, export each full introducing/fix commit with
`git -c core.autocrlf=false archive --format=tar REF` into separate disposable
directories. The original preflight used CPython 3.14.7 with the repository's
then-current locked environment; this package does not freeze a complete
historical dependency installation or prove cross-version compatibility. For each fresh
process, set its working directory, `PYTHONPATH` and `ORACLE_SNAPSHOT_ROOT` to that export,
`ORACLE_STATE_ROOT` to a new empty evaluation directory,
`RESEARCH_SWARM_ROOT`, `RESEARCH_SWARM_GROK_AUTH_PATH` (a fake reference) and
`RESEARCH_SWARM_GROK_ISOLATION_ROOT` inside that state directory, and
`PYTHONDONTWRITEBYTECODE=1`. Run the corresponding retained short script with
`python -c`. Each script asserts that its imported source belongs to the export.
The preflight records state exactly what was executed and which source hashes
were checked. Do not give the evaluator data or fixed tree to a reviewer.

The retained packet manifest digest uses compact sorted-key canonical JSON,
not pretty-file bytes. Normalized reviewer prefixes are `${CASE_ROOT}`; native
observation prefixes are `${EVALUATOR_ROOT}`. Original final-text hashes are
retained separately. Invocation outputs are indexed by original serialized-byte
digests rather than republishing source dumps; these receipts alone do not
replay omitted output bodies. The reused pair's original hashes/text match v1.
Protocol and oracle publication hashes were checked against `git show`, not inferred from
Windows working-copy bytes. UTF-8/LF publication formatting is separate from
the original preflight-byte provenance. Private paths, unrelated environment
fields and hidden reasoning are omitted.

Further reviews would constitute a new evaluation requiring a new justified
question and preregistration. The bounded repair is not extended to obtain a
preferred result. This report supports retaining the current workflow and
declining automatic adoption; it does not authorize a new review service or
changes to `AGENTS.md`.

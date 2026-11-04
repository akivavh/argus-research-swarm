# Issue #173: native workflow worker, offline feasibility

The subsequent [pending-only candidate projection](pending-projection.md)
reuses current validators and records the private-target/material limitation.
It does not activate a live worker or change the historical observations below.

Date: 2026-11-03. Inspection baseline: `8168df2`; publication base: `b672280`
(`origin/main`, identical runtime code).

The native workflow is a plausible worker; its reproducible current headless
lifecycle is not yet proved. The smallest next experiment is a persistent stock
ACP session driving native workflow commands and retaining the native artifacts.
Do not build a new orchestrator or change the PANEL default before that works.

Success means one bounded native attempt can be launched, observed, stopped and
resumed without a model keepalive, then converted into an Argus result whose cited
URLs are all accounted for and whose seal passes `verify_run`.

This is an offline proposal, not a completed spike, a migration decision, or
authorization to spend. No research run, workflow, prompt, replay, build, or model
call was launched. The historical research subject remains paused.

## Evidence and its limits

- [Issue #173](https://github.com/akivavh/argus-research-swarm/issues/173) is open
  and has no comments at inspection. Its proposed keep-the-model-turn-open
  workaround is historical evidence, not a current native-transport test.
- The historical native workflow `wf_01a0ca8fd0857cd08bec890b8dfe1b6e` has
  `status=complete`, manifest version 4, eight finished agents, an agent-count
  budget of 128, and `agent_usage_incomplete=false`. Its child token sum is
  **3,916,966**, and `elapsed_ms_floor=1,180,113`.
- Its `journal.jsonl` contains eight `spawn_agent` results and one
  `write_scratch_file` result. The structured outputs preserve **24 candidate
  claims, 24 verdicts, 16 supported and eight unsupported verdicts**. Claim
  evidence and original/verifier source locators are recoverable offline.
- `scratch/report.md` exists: 22,847 bytes, 25 HTTP URL occurrences, **19 unique
  HTTP URLs**. Candidate/verifier locator union also has 19 HTTP URLs. The
  issue's historical “39 URLs listed” is not reproduced by these two artifacts;
  a broader session inventory may measure another population. Do not silently
  replace one denominator with the other.
- `state.result_summary` contains no HTTP URLs in this historical run. It is
  not an adequate export. The current pinned public tracker also summarizes
  structured completion to prose and caps it at 16 KiB [S4]. Preserve the full
  scratch report and journal rather than relying on the chat summary.
- No HTML/PDF source files were observed inside that workflow directory. Its
  structured evidence strings are not retained origin bytes or an Argus ledger.
  This inspection does not assert that the entire native session has no saved
  tool payloads. Native tool payloads would still require provenance validation.
- Argus counterpart `rs_01M357G0DDP5704Z3DHKRXCKJD` is locally present with
  `COMPLETED`, contract emitted, **5,207,633** actual tokens, a sealed 12M ceiling,
  and a historical 9,318,924 estimate. Its canonical record has 148 claims,
  74 sources, 64 `retrieved` sources, and **56 sources with artifact references
  and verified origin bytes**, as declared by that historical record. This
  inspection did not revalidate those source bytes. Those are different counters: `retrieved` alone
  must not become the new “sources with bytes” metric. Its receipt records
  96 WebFetch, 45 WebSearch and eight XSearch calls.
- The current MCP client's `verify_run` was refused with `ACCESS_DENIED` because
  this historical run belongs to its originating client. No successful current
  verification is claimed and no identity or access boundary was changed.

The historical pair supports artifact-shape and cost hypotheses only. It is not
a current control, a forecast of the new worker, or evidence of hybrid success.
The normalized [historical projection](historical-evidence.v1.json) contains file
digests and counters without the original question, source URLs or local paths.

## What already exists

Read first: [operating model](../../operating-model.md), especially the workflow
relationship and usage ledger; [troubleshooting](../../TROUBLESHOOTING.md),
especially native fetch versus host capture, cancellation, and usage cutoffs.

| Existing mechanism | Reuse | Residual gap for this spike |
|---|---|---|
| `prepare_isolated_grok`, binary/config seals, preflight | Per-attempt home/cwd, credential reference without reading credentials, no updater, no imported instructions | Main intentionally sets `GROK_WORKFLOWS=0` and `GROK_SUBAGENTS=0`; a native worker needs its own explicit, sealed opt-in isolation contract. Do not relax the current CLI worker. |
| `Provider.invoke` / `reconcile`, `ProviderInvocation`, `ProviderReceipt`, `ProviderResult` | One physical attempt, watchdog, cancellation/process-tree handling, trace digests, usage and durable artifact paths | Native workflow id, child session set, workflow status/revision, resume generation and aggregate accounting are not represented as a native worker contract. |
| `WorkerOutput.from_mapping`, merge/controller/compiler | Existing sources, claims, coverage, gaps, exact citation rules and contract seal | Native prose/claim schemas do not satisfy `dynamic-worker-output.v1` automatically. Native supported=true is a verifier judgment, not adoption. |
| `host_fetch`, `ProviderArtifact`, `RetentionStore` | Host-owned retrieval, canonicalization, immutable raw/canonical hashes, exact quote/locator verification, inaccessible causes | Current provider fetches trace-derived artifacts; it does not guarantee that every report-only URL gets a fetch/accounting row. A URL-list ingestion contract must not fabricate a native WebFetch receipt. |
| Intake, checkpoints, MCP lifecycle, usage budget | Idempotency, owner-input pause before spend, get/resume/cancel, per-run ceilings, receipts and `verify_run` | A provider-internal native workflow needs safe-point mapping; intake owner-input pause is not proof of an in-flight native owner-input channel. |

Relevant implementation anchors: `research_swarm/provider.py:1449`, `:1724`,
`:1803`, `:2122`, `:3203`; `grok_isolation.py:181`, `:475`;
`retention.py:158`, `:210`; `controller.py:5299`, `:5779`;
`usage_budget.py:68`; `archive.py:531`; `service.py:3242`.

## Native and maintained alternatives

External sources below are official documentation/public implementation
orientation, inspected directly without a new swarm research run. The proposal
does not promote them to a swarm-verified research finding. Exact source links
pin the public 1.0.45 baseline; stock installed 1.0.46 is a different binary.

| Route | Compatibility and reuse | Maintenance/license | Decision for the experiment |
|---|---|---|---|
| Stock single-turn headless `grok -p` | Already integrated with Argus process/trace capture. Direct `/deep-research` launches in background and returns `ok_end_turn` in public source [S1]. Hidden background wait defaults to 600 seconds but tracks `Task` and `Subagent`, with no `Workflow` entry [S2]. | First-party released CLI; public source Apache-2.0 [S6]. | Keep as baseline. Background wait alone is not proof of workflow lifetime, especially between phases. Measure it before claiming a fix or impossibility. |
| Persistent `grok agent stdio` ACP | Native transport keeps the session alive independently of the first prompt. Native slash management supports runs/pause/resume/stop; `x.ai/session_notification` carries workflow status, revision and per-agent usage [S3]. | First-party Grok; ACP specification and official Python SDK are maintained; SDK Apache-2.0 [S7]. | **Recommended bounded next test.** Reuse protocol and native management; no custom scheduler or model keepalive. Only add an Argus boundary after this route works. |
| Prompt asks the parent model to wait | Historical successful completion exists, with no reproducible current bounded contract. Adds parent-model behavior and possibly unbounded extra turns/accounting. | Uses stock CLI; the waiting discipline is Argus maintenance. | Fallback only if the native route demonstrably cannot meet the lifecycle contract; not a default implementation. |
| Patch/fork public native runtime | Could add workflow-aware headless pending work and an exact structured export. Requires a distinct binary identity, Windows validation and ongoing upstream maintenance. | Public Grok Apache-2.0; published source explicitly says Windows source builds are best-effort [S6]. | Defer until a measured native gap requires it. Do not modify or build the #275 candidate owned elsewhere. |

The official workflow announcement promises saved progress and cited reports [S5];
it does not establish an external headless lifecycle, an origin-byte archive or
a hard per-run token ceiling.

## Zero-generation local observations

Using `prepare_isolated_grok`, an isolated home/cwd, no authentication path, no
updater, and Windows `CREATE_NO_WINDOW`:

- Stock binary reports `grok 1.0.46 (2765805b9442)`.
- `--help` and `inspect --json` exit successfully. Help describes `--single` as
  a single-turn prompt that prints a response and exits. No workflow/background
  options appeared in ordinary help; public source marks its background controls
  hidden. Absence from help does not prove absence from the binary.
- `inspect` reports `projectTrusted=false` and one unknown-field warning for
  `claude_compat`. This is the current main isolation's observation, not a
  verified #275 readiness result or a reason to alter global trust/config.
- ACP `initialize` succeeds with protocol 1 and advertises `loadSession`, list,
  resume and close. It advertises `grok.com` authentication. Unauthenticated
  `session/new` returns error `-32000`; no session was created. No authentication
  or `session/prompt` was sent. Process exits cleanly after stdin closes.

See [CLI probe](local-probe.v1.json) and [ACP probe](acp-probe.v1.json).
This proves a reachable transport, not launch, command discovery, authentication,
workflow persistence, cancellation, resumption, or output completeness.

## Minimum prospective integration boundary

This is a conceptual diff, not code to implement before the native test:

1. Add one explicit `worker_kind=grok_workflow` selection and its sealed
   isolation/capability contract. Retain the current CLI worker and all existing
   PANEL/BATCHES/roster semantics. Exact placement of that option requires the
   existing request/roster schema review; do not smuggle it into ignored fields.
2. Inside one provider attempt, use stock ACP with a continuously drained event
   stream. After successful native capability/command discovery, launch the
   builtin workflow through the native named-workflow parser with JSON args
   containing `query`, `breadth`, and an explicit `agent_budget` [S8]. The plain
   `/deep-research` builtin path passes `agent_budget=None` [S1]; putting budget
   prose in the research question is not enforcement. Prove equivalent builtin
   script selection and record resolved script/args digests.
3. Do not equate a returned prompt response with workflow completion. Bind the
   workflow id to the owning session and attempt. Consume monotonically revised
   native status notifications and read the persisted matching state. Copy
   script, args, journal, full scratch report and required child traces into
   Argus-owned paths before finalization. Reject path escapes/symlinks and digest
   mismatch; never retain arbitrary paths supplied by report prose.
4. Build claims from the structured journal plus the pinned native script's
   deterministic claim-id mapping. Check every verifier's assigned id set before
   mapping verdicts. If that mapping is not stable/exportable, the exact gap is
   a structured native export, not a reason to hallucinate ids from prose.
   Preserve exclusions and uncertainties. Bind each adopted Argus claim to the
   actual retained canonical bytes and exact unique quote/locator. Paraphrased,
   missing or mismatched evidence remains insufficient/follow-up; an extra model
   extraction/judgment call requires its own estimate and authorization.
5. Inventory every cited HTTP(S) URL in the full report, original/verifier
   locators, and other citation appendices. Normalize with original-to-final URL
   mapping and deduplicate without losing citation occurrences. Reuse host fetch
   for each lead, preserve the host fetch provenance, and produce exactly one
   retained-or-inaccessible disposition per cited URL. Non-HTTP/local locators
   need their own explicit supplied-source disposition, not HTTP fabrication.
6. Extend the receipt/provenance boundary for native workflow identity, actual
   script/args hashes, native revisions/status, child traces/models, journal and
   report hashes, capture completeness, URL disposition totals, usage attribution
   and cancellation/resume history. Existing `verification_class` remains based
   on the current Argus source/profile rules, not the name “Verify”.

Required lifecycle and budget contracts before a paid spike:

- **Budget:** seal a fresh estimate and explicit token ceilings/reservations for
  all three arms, including parent transport/model overhead, native children,
  retries, conversion calls and in-flight exposure. Native `agent_budget` bounds
  agent count, not token consumption. Argus currently stops future dispatch after
  retrieving attempts; in-flight attempts may overshoot. No hard token cap is
  established here. If an enforceable hard ceiling is required, this is an
  unresolved blocker until the native boundary can enforce it.
- **Quota:** #275 validation/activation and a fresh quota observation come first.
  Total new reserved exposure must fit both the authorized campaign/run ceiling
  and the remaining allowance under **80% of the weekly pool**, accounting for
  already consumed/reserved spend. No credit purchase, default 50M substitution
  or autonomous repeat loop follows from this proposal. The currently inspected
  native billing surface reports a percentage and period, but does not establish
  a weekly reservation or maximum charge per active call. Argus's token cutoff
  stops subsequent dispatch after receipts; it does not bound calls already
  active. Local cancellation does not establish a maximum delayed backend charge.
  Consequently, a dated balance below 80% is insufficient admission for this
  spike. No token-to-percentage conversion, arbitrary reserve or paid calibration
  is proposed; the paid lifecycle and three-way comparison remain blocked.
- **Cancel:** native `/workflow stop` must reach children and drain them; retain
  evidence and measured usage before acknowledging cancellation. Process-tree
  termination is the bounded fallback. Prove there are no live orphan children.
- **Resume:** use the same persisted session/workflow and journal; no implicit
  relaunch. Public source resumes paused/failed/cancelled workflows but excludes
  interrupted/complete states [S4]. Old manifest restoration may invalidate
  resumption. Prove the selected binary reuses finished work; never test this by
  resuming the paused historical research material.
- **Owner input:** Argus can park before dispatch today. An in-flight request must
  stop at a native safe point and persist the question/input binding. Do not
  promise that cancelling an ACP prompt pauses a background workflow.
- **Trace and usage:** account for every native child and retry; compare native
  rows/journal to actual session usage and child traces. Never double-count child
  tokens already rolled into a parent's terminal usage, or present missing usage
  as zero. State rows alone are insufficient if native accounting is incomplete.

## Observable viability and prepared three-way comparison

The next authorized exercise needs one new, public, issue-173-specific question
and one frozen corpus. A suitable normalized question is: “Which native Grok
workflow mechanisms satisfy Argus's worker lifecycle and evidence-retention
contract, and which minimum integration gaps remain?” Freeze the Argus contract
and provider files at an identified commit, the selected Grok public source,
official workflow/ACP documents, and seed URL inventory with hashes. Do not use
the paused historical question as load.

Before provider spend, write failing lifecycle/ingestion tests for launch-response
versus terminal workflow, inter-phase idle gaps, owner cancellation, interrupted
resume, journal id mismatches, report-only URLs, fetch failures and missing usage.
Use fixtures for the conversion and lifecycle fault cases; preserve the originals.
An actual paid workflow must exercise the issue behavior: a report about Argus
is not evidence that the worker survives prompt completion or obeys cancellation.

| Same-day arm | Frozen input | Result needed |
|---|---|---|
| A: current Argus PANEL | Same normalized question/corpus and explicitly sealed roster | New control run id, current token/time/trace/source/claim counters and `verify_run`. |
| B: native alone | Same normalized question/corpus, exact native script/args and budgets | Native workflow/session ids, actual transport survival, native claims/verdicts, full report/cited URL inventory, all child usage and traces. |
| C: Argus over native | Same as B plus the minimal Argus boundary | Completed/sealed hybrid run id, passing `verify_run`, every cited URL retained with bytes or inaccessible with a cause, exact retained claim bindings. |

Record actual tokens (separating child/parent and missing telemetry), wall time,
search/fetch counts with trace coverage, cited URL denominator, raw/canonical
byte-backed sources, inaccessible causes, claims by epistemic disposition,
excluded candidates and verification outcomes. Record corpus differences or
fresh web changes; the historical pair cannot serve as a controlled arm.

The first lifecycle proof is an authenticated native attempt surviving the launch
prompt's return and every inter-phase gap until a persisted terminal outcome,
with completed artifacts read back. Pause/stop/resume fault cases must also be
demonstrated under bounded authorization before claiming those controls work.

If native lifecycle fails reproducibly, preserve that failure and prefer the
current lenses while filing the exact native transport gap. If lifecycle works
but retention/claim binding fails, keep the native output as unadopted leads and
implement only the measured boundary gap. Only after all gates pass compare
cost/quality to A and consider the worker as an option. Making it the PANEL
default needs a separate decision; this offline work does not establish it.

## Offline publication checks

The three JSON projections parse, local document links resolve, and the four
new files contain no local account or credential paths. `git diff --check`
passed. This worktree's locked test environment passed `verify_gate.py` with
`passed=true`, `collected=1470`, at `2026-11-03T03:17:08.738459Z`.
That suite result validates the documentation-only publication against the
unchanged runtime; it does not establish the pending native lifecycle or hybrid
acceptance. No new provider call, archive mutation or runtime change occurred.

## External source anchors (orientation)

[S1]: https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/acp_session_impl/slash_exec.rs#L757
[S2]: https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-pager/src/headless.rs#L1195
[S3]: https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/workflow/notify.rs#L154
[S4]: https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/workflow/tracker.rs#L751
[S5]: https://x.ai/news/workflows
[S6]: https://github.com/xai-org/grok-build
[S7]: https://github.com/agentclientprotocol/python-sdk
[S8]: https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/acp_session_impl/named_workflow_args.rs#L104

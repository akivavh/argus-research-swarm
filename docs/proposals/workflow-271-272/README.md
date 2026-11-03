# Native workflow and shared instructions: proposal for #271 / #272

Status: **unapplied proposal**, 2026-11-03. Reference: `origin/main` at
`85a178aa1f900596fe10f6f42dd6cd390204f0bf` (after PRs #295 and #296).
Refs [#271](https://github.com/akivavh/argus-research-swarm/issues/271),
[#272](https://github.com/akivavh/argus-research-swarm/issues/272).

Acceptance for this document: a maintainer can review an exact, unapplied
instruction change and a bounded native-hook pilot with explicit coverage,
failure cases, and remaining evidence. It must not imply that a client is
protected merely because a configuration parses or a script passes a unit test.

## Recommendation and decision boundary

Keep the shared project rules in root `AGENTS.md`. First clarify which existing
mechanisms belong to Grok and which are project policy. Do not move mandatory
rules into nested files or skills until actual loading is demonstrated for each
affected client. Do not add root `CLAUDE.md` merely because an older survey
assumed Claude could not load `AGENTS.md`.

For #271, the smallest useful next implementation would be **native command
hooks in warn-only mode**, with non-mutating file checks, explicit test
selection, and a separate focused result. No formatter writes, automatic import
removal, enforcement, new proxy, provider calls, or tool adoption follows from
this proposal. The existing Grok verification gate remains intact.

The included [governance.proposed.diff](governance.proposed.diff) changes only
`AGENTS.md` wording and adds a real focused pytest example. It does not add
`CLAUDE.md`, nested instructions, rules, hooks, dependencies, or global settings.
**Human confirmation of that exact diff is required before application.**
The separate [native warn-only pilot](native-warn-pilot.md) now includes an
[exact implementation diff](native-warn-pilot.proposed.diff), proposed tests
and [static validation](native-warn-pilot.validation.json). It targets only
Windows Codex CLI 0.160.0; it has not been applied or executed in any worktree.
Only its two Python files were subsequently extracted outside agent worktrees
for [isolated unit validation](native-warn-pilot.offline.json); no governance
or client configuration was extracted or activated.
Its application and native runtime/trust exercises require separate confirmation.
Neither issue is complete: native event exercises and comparable startup-token
measurements have not been performed.

The [entry/history compatibility review](native-warn-pilot.compatibility.json)
pins the existing npm-native 0.160.0 executable and keeps that route preferred.
It corrects the overbroad attribution of generic alpha-version observations
to both local entries. The candidate bytes are unchanged; current-history
replay and native dispatch remain untested.

## Existing material and alternatives

The repository has root `AGENTS.md` (141 lines, 16,489 bytes),
`CONTRIBUTING.md` (test commands and final-suite obligation),
`.grok/config.toml` (path/command denials), `.grok/hooks/workflow.json`
(PreToolUse / Stop / SubagentStop / StopCancelled),
`scripts/{guard_tests,guard_issue_close,guard_issue_create,verify_gate,repo_root,log_gate_ceded}.py`,
and focused tests for those scripts. There is no tracked project `.codex/` or
`.claude/` runtime configuration and no root `CLAUDE.md`. Candidate catalog
`CLAUDE.md` files are data, not a shared developer-session integration.
The documentation entry points are `CONTRIBUTING.md`,
`docs/operating-model.md` and `docs/TROUBLESHOOTING.md`; no ADR/decision index was
found in the tracked tree. Absence of an index is not evidence of no decisions.

Current workflow commands use absolute script paths to a principal checkout.
`repo_root.py` accepts the event cwd only when that exact directory contains the
Argus markers; otherwise it falls back to the script's checkout. It does not
search Git top-level from a nested cwd. This is an inspected implementation
limit, not a demonstrated native-session failure: the relevant client payload
has not been exercised. The proposed pilot must prove worktree selection from
both root and nested cwd without changing the existing gate in this proposal.

[#267](https://github.com/akivavh/argus-research-swarm/issues/267) is CLOSED via
PR #295. Its [evaluation](../../evaluations/static-checks/2026-11-02/evaluation.md)
dispositions are report-only/drop: no Ruff/type/import/dead-code/dependency
configuration or Git-hook manager was adopted. Its native reports, versions,
manual samples and baseline feasibility can be reused; an approved project
type-check baseline cannot be assumed. #274 is CLOSED via PR #296. #273 concerns
a module-separation plan; this proposal neither reopens tool selection nor
splits modules.

| Route | Benefit and gap | Disposition |
|---|---|---|
| Existing commands, invoked explicitly | Available now; avoids claiming event coverage. The operator must select files/tests. | Retain as the honest fallback. |
| Native per-client command hooks | Direct lifecycle events; needs thin input/output adapters, trust and actual runtime exercises. | Recommended next pilot after review. |
| Public hook bundles | Supply useful freshness/loop patterns; checker policy, Windows behavior and receipt semantics differ. | Compare ideas; adopt no bundle. |
| Enforce immediately | Would claim protection before coverage/noise/loop behavior is measured. | Do not adopt. |

Primary documentation and public implementations were fetched for orientation;
they are **not swarm-retained decision evidence**. No research run was started.
The sources below remain to be retained/verified through the existing swarm
workflow before they support an adoption decision under R5. No code was copied.

| Source | Observed maintenance/license | Reuse and concrete gap |
|---|---|---|
| [Codex hooks](https://learn.chatgpt.com/docs/hooks) and [instruction discovery](https://learn.chatgpt.com/docs/agent-configuration/agents-md) | Official pages fetched 2026-11-03; runtime feature, not vendored source. | Native hooks, hash trust, canonical tool aliases. Does not prove this app dispatches a particular hook. |
| [Claude hooks](https://code.claude.com/docs/en/hooks) and [memory](https://code.claude.com/docs/en/memory) | Official pages fetched 2026-11-03. | Native hooks and AGENTS support. Installed CLI is older than the live documentation; test supported payloads. |
| [Grok hook manual](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/10-hooks.md) | Official maintained source, main fetched 2026-11-03; not pinned to installed build. | Stop can continue, but errors fail open and continuation is capped. The older [web page](https://docs.x.ai/build/features/hooks) says only PreToolUse blocks; do not silently conflate the documents. |
| [Official Claude hook patterns](https://github.com/anthropics/claude-plugins-official/blob/main/plugins/claude-code-setup/skills/claude-automation-recommender/references/hooks-patterns.md) | Repository not archived; pushed 2026-11-02; Apache-2.0 metadata. | Examples for edit/test hooks, not Argus file selection or receipt validation. |
| [python-evidence-gate](https://github.com/mdalexandre/python-evidence-gate) | Not archived; pushed 2026-06-24; MIT metadata. | Relevant checks-after-edit pattern; fixed Ruff/mypy policy does not match #267's non-adoption. Windows/runtime compatibility untested. |
| [kvitansiya](https://github.com/Dilshod-Abdullayev/kvitansiya) | Not archived; pushed 2026-10-01; MIT metadata. | Fresh evidence and bounded Stop pattern; broad claim receipts do not replace Argus's test baseline. Compatibility untested. |

Repository metadata dates show activity, not a maintenance guarantee. Public
experiments quoted in the issues have not been reproduced and predict no token,
correctness or productivity gain for this repository.

## Native observations without a model request

Commands were run with a non-login shell, in the reference worktree, without a
prompt, turn, external reviewer, trust mutation or hook installation.
Only selected configuration fields were read; no authentication material is
included in this package. See [observations.json](observations.json).

| Surface | Observed | What remains unproved |
|---|---|---|
| Codex local CLI 0.160.0 | `codex debug prompt-input` exits 0. Root project text appears in full exactly once in its rendered input. Selected user byte budget is 65,536. | Renderer output is not a model request, token counter, hook execution, or proof of this app's loading. |
| Grok local CLI 1.0.46 | `grok inspect --json` reports projectTrusted=true; project instructions and all current project hook handlers are discovered. Root estimate is 4,122 approximate tokens. | Discovery/trust is not invocation or a passing gate. No trust was added here. |
| Claude Code local CLI 2.1.292 | Version/help available; no root or counted ancestor CLAUDE instruction file was found. A user-level global CLAUDE file exists, which current docs exclude from the AGENTS-fallback suppression check. | AGENTS loading, deduplication and effective plugin mode require a native session diagnostic; no session was started. |
| Codex desktop app | No app runtime/version/loading/hook dispatch measurement was made. | A separately installed CLI does not establish app behavior. |
| Hosted/cloud tools | No claim of project command-hook coverage. | Codex hosted tools are outside documented local tool interception; cloud-orchestrated Work has different managed-hook support. |

The selected Codex user configuration has hook trust state, but no inline
lifecycle handler definitions and no user `hooks.json` was found. Plugins and
managed sources were not enumerated; this is not a claim that all hooks are
absent. Claude user configuration declares PreToolUse and SessionStart events;
it supplies no project post-edit/Stop integration for #271. Grok also discovers
compatibility sources; adding a Claude configuration could therefore create
duplicate Grok invocations and must be checked before adoption.

| Metric | Before | After |
|---|---|---|
| Root lines | 141 | Candidate only: 145; unapplied. |
| Root normalized LF UTF-8 bytes | 16,348 (16,489 on-disk CRLF bytes) | Candidate only: 17,997; same LF counting method. |
| Root text in Codex native render | Full text, exactly once | N/D: proposed governance was not applied. |
| Root in Grok discovery | Present; native approximation 4,122 | N/D: proposed governance was not applied. |
| Claude effective loaded files | N/D: session required | N/D |
| Actual instruction/startup tokens, all clients | N/D: no native offline token count established | N/D |

Neither bytes/4 nor JSON size is an actual startup-token count. A shorter file
would not establish improved compliance. Future comparisons need the same
version, model, cwd, settings, prompt and source tree, with loaded paths,
truncation, tokenizer/counter and correctness recorded. Native render/discovery
can establish only their own outputs. Provider-backed measurements are outside
this proposal's authorized work.

## #271: smallest realistic warn-only pilot

The exact limited candidate and future validation are in
[native-warn-pilot.md](native-warn-pilot.md). The requirements below describe
the wider cross-client evidence still needed; they do not imply that every
surface is implemented or supported by the Windows Codex candidate.

1. Use one native command handler per event/client; no prompt/agent hook or
   background proxy. Post-edit checks report only. Run dependent stages
   sequentially inside that handler because independent native handlers may run
   concurrently. Resolve Git top-level from event cwd; verify the Argus markers
   and worktree identity. Reject traversal/outside paths; an unresolved cwd is
   UNVERIFIED rather than silently falling back to the principal checkout.
2. Select every changed `.py` path in a multi-file patch, added files included.
   Prefer the runtime's complete edited-path list where supplied. Evaluate
   Claude's documented native FileChanged/watchPaths and PostToolBatch routes
   before writing a watcher or batch coordinator; support in 2.1.292 is not
   established. A filename matcher alone is not a recursive watch guarantee.
   Where native events lack a complete path inventory, the candidate fallback
   is pre-call dirty/untracked inventory plus post-call content hashes. Git HEAD
   diff alone repeats pre-existing changes and misses later writes to already-
   dirty files. Handle deletion/rename explicitly. Per-file input is a hint;
   never infer a shell write solely by parsing its command text.
3. Codex documented matchers: `apply_patch` (aliases Edit/Write) and `Bash`
   (including unified exec). Claude: Edit/Write/MultiEdit where exposed, Bash
   and PowerShell where exposed. Grok: native editor aliases plus shell routes.
   Capture failure events or reconcile at Stop because a failed shell command
   can still have written files. Multi-file aliases, asynchronous command
   completion and actual envelope fields must be proven per installed client.
4. Reuse #267's pinned Ruff 0.17.3 for a prospective, explicitly scoped report:
   `uvx --from ruff==0.17.3 ruff check --no-fix --select E4,E7,E9,F --output-format concise -- <selected-files>`.
   This is a proposed command, not an adopted configuration or an executed check.
   No `--fix`, `--add-noqa`, format write or F401 deletion. Optionally report
   `ruff format --check -- <selected-files>` once at Stop, not after each edit.
5. Type stage initially reports **UNCONFIGURED**. #267 adopted no baseline.
   If a later approved pilot chooses its basedpyright standard-mode candidate,
   use a pinned checker and explicit native project configuration/interpreter;
   analyze the project/import context, then attribute diagnostics to selected
   files. A per-file invocation alone is not proof of module-wide type safety.
   Do not call type-checking acceptance met while that stage is unconfigured.
6. Stop selects newly changed/added tests themselves and an explicit,
   reviewable module-to-test mapping. Initial runnable example for the existing
   gate/root helpers: `uv run pytest -q tests/test_repo_root.py tests/test_verify_gate.py`.
   Include selected files/node IDs and the mapping reason in feedback. For
   unknown mappings, dynamic imports, shared fixtures, configuration changes,
   empty selection with changed Python, or missing tests: UNVERIFIED, plus a
   full-suite rerun command. Do not build a new graph selector before simple
   mappings are shown insufficient; #267's import contracts were only trials.
7. Establish the focused time cap from observed commands before approval of
   actual hooks. Record the chosen cap and why it fits those measurements.
   A timeout, collection error, unreadable result or zero collected tests is
   UNVERIFIED/FAIL, never PASS. Bound child processes and verify no orphans on
   Windows; a timeout parameter alone does not prove process termination.

Warn-only means exit 0 with no deny/block, no automatic continuation, and no
change to tool output. Use each client's documented diagnostic channel only
after proving feedback is visible. In particular, do not emit Stop
`additionalContext` as a warning: it can request another round. If no
non-continuing warning is visible in a client, report that client unsupported
and retain the explicit command fallback. Do not equate silence with success.

### Focused result, final receipt and loops

Keep focused output outside `.grok/gate-last.json`. The full gate's current
receipt stores pass/time/collected; it has no revision or content digest and is
not by itself evidence that tests ran after the final edit. `VERIFY_ARGS` can
also change the gate's scope: **never use it for this focused pilot**. Focused
commands must not write or lower the full-suite baseline.

For the future pilot's result, retain client/version/event/turn/worktree,
selected paths and content digests, command, start/end, timeout, collection
count, outcome, diagnostics and rerun command in the approved native artifact
location. A later edit invalidates that result. Hash the existing full receipt
before/after each focused exercise and require equality. No new receipt file
or schema is adopted by this proposal.

Warn mode requests **zero continuations**, including repeated Stop calls. Dedup
unchanged feedback by turn + input/content digest; report REPEATED_FAILURE,
not PASS, and do not rerun the same expensive checks without a new edit or
explicit rerun. If enforcement is ever proposed separately, permit at most one
requested continuation for an unchanged failure, honor `stop_hook_active`
(Claude/Codex) or `stopHookActive` (Grok), and preserve failure/unverified status
when the bound is reached. Product loop caps are a backstop, not proof of green.
Existing `verify_gate.py` mentions the active flag but does not read it; this
proposal does not change that gate's behavior.

Final verification remains `uv run pytest -q` after the final edit, and the
existing Grok gate where applicable. Preserve the gate's pytest-summary /
complete-progress interpretation; do not translate its exit 0 into PASS because
it also emits a blocking JSON object with exit 0. A focused pass can never be
presented as a full-suite pass.

## Required evidence before either issue can be completed

All rows are **pending actual native runtime exercises**, except the existing
script/unit checks referenced in the rule map. A manually invoked adapter or a
configuration parse is not an event-dispatch exercise.

| Exercise | Positive evidence | Negative evidence / failure requirement |
|---|---|---|
| Single/multi-file Python edits | Every affected file selected in the actual worktree, checks ordered | Non-Python and outside-worktree paths not treated as verified Python edits |
| Shell/PowerShell and partial failure | New, dirty, untracked, renamed and deleted paths reconciled | A failed command that wrote a file is not missed; reads do not trigger false writes |
| Fresh import then use | Import remains after first edit and is used by the next | No automatic unused-import deletion or formatting mutation |
| Lint/type | Clean fixture PASS; exact diagnostic and rerun command for known defect | UNCONFIGURED type stage remains unverified; malformed tool output never passes |
| Related tests | Added tests included; deliberate assertion failure reported with node IDs | Missing/ambiguous mapping, zero tests, collection error and timeout are explicit |
| Stop repeated/stale result | No automatic continuation in warn mode; result after latest edit | Repeated unchanged failure stays failure, no loop; stale pass invalidated |
| Receipt isolation | Full receipt bytes/hash unchanged by focused runs | A focused pass cannot overwrite collected baseline or authorize completion |
| Trust/coverage | Native hook trace identifies source, version and payload | Untrusted/changed hash, missing handler, crash and timeout show a visible gap |
| Loading/scope | Shared instructions appear once; scoped rules activate for intended file/cwd | Root-start Codex editing a nested area and unrelated-file access do not silently lose mandatory rules |
| Client boundaries | CLI and app measured independently when targeted | Hosted tools, external editors, disconnected/background processes and cross-worktree writes are named gaps |

Record elapsed time, selected/changed-file coverage, missing events, diagnostic
noise, timeouts, repeated failures and actionable repairs for each target
client. Recommend enforce/warn/drop from those observations. No gain or full
coverage is claimed here. If the target is the desktop app rather than the
local CLI, its native event tests are indispensable; building a proxy is not
the fallback for an unmeasured capability.

## #272 rule mapping and exact proposed change

[rule-map.md](rule-map.md) maps every normative clause in current project
`AGENTS.md`, including unnumbered constraints, command procedures and authority.
No rule is removed as stale merely because it describes a mechanism. No
mandatory rule is relocated. Narrow client-specific qualifications correct
overbroad wording while preserving the reason for each obligation.

The `AGENTS.md` clarification and the separate native-pilot implementation are
exact, independent diffs for review, not applied repairs. The pilot names its
limited target surface and leaves the type stage UNCONFIGURED. Source retention
under R5, implementation/trust approval and authorized native runtime exercises
remain necessary before adoption. The present proposal grants none of those.

## Verification of this documentation package

`git apply --check` accepts the proposed diff without applying it. The active
`AGENTS.md` hash is unchanged; only `docs/proposals/` has tracked candidates.
Local links and the absence of personal filesystem paths were checked. The
existing focused command above passed **14 tests in 0.92 s** (6.084 s measured
wall time including launcher overhead), using this worktree's locked environment.
The generated full-suite result and environment are recorded in observations.json.
Those historical tests verify the original proposal package and existing
scripts, not the new inert candidate. Its static evidence is in
[native-warn-pilot.validation.json](native-warn-pilot.validation.json); no
unchanged-code suite was rerun. The separate
[isolated unit evidence](native-warn-pilot.offline.json) retains the initial
41-pass/1-failure result and the affected case's subsequent pass after correcting
its strict expected order. No final whole-candidate-suite rerun is claimed.
None of these records establishes native hook dispatch, cross-client loading,
active protection or issue completion.

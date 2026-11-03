# #271 native warn-only pilot: exact, unapplied candidate

Status: **INERT / NOT INSTALLED**, 2026-11-03.
Reference tree: `85a178aa1f900596fe10f6f42dd6cd390204f0bf`.
Refs [#271](https://github.com/akivavh/argus-research-swarm/issues/271) and
[#272](https://github.com/akivavh/argus-research-swarm/issues/272).

Acceptance for this delivery: an exact patch, its limited target surface, failure
behavior, static checks, isolated unit results and future runtime exercises are
reviewable. Neither full diff nor governance is applied. Subsequent offline
validation extracts only the two Python files outside agent worktrees; no native
hook configuration is extracted or dispatched.

## Exact scope

[native-warn-pilot.proposed.diff](native-warn-pilot.proposed.diff) adds three files
**only if separately approved and applied**:

| Candidate target | Purpose |
|---|---|
| `tests/test_workflow_warn_pilot.py` | 17 test functions, with parametrized cases; isolated unit results below, native dispatch untested. |
| `scripts/workflow_warn_pilot.py` | Thin event adapter; content snapshots, ordered reports and explicit test mapping. |
| `.codex/hooks.json` | One native command handler for each of UserPromptSubmit, PreToolUse, PostToolUse and Stop. |

No active file changed. In particular, this delivery leaves root instructions,
Claude/Grok settings, hooks, trust, dependencies, gate code and its receipt alone.
The existing [governance diff](governance.proposed.diff) is a separate, unchanged
proposal, SHA-256
`7a8553b1c45ebf50b32c4bea0dd3fcc81c6478efaed0c8322a3727bc4f82ae16`.

The selected candidate surface is **Windows + Codex local CLI 0.160.0**.
The concrete client is the already available npm-native x64 executable, invoked
by absolute path and pinned to the official release hash; see the
[entry/history compatibility review](native-warn-pilot.compatibility.json).
Desktop, cloud, hosted tools, other platforms, Claude and Grok are not qualified
by this patch. No instruction file is moved and no startup-token saving is claimed.

## Reuse, alternatives and the native gap

Reuse the repository commands, #267's **REJECT/report-only** result, the existing
Ruff 0.17.3 report recipe, and the native client lifecycle. #267 supplies neither
an adopted lint policy nor an approved type baseline. The earlier comparison in
[README.md](README.md#existing-material-and-alternatives) remains the comparison;
no new research run, tool selection, public bundle adoption or code copying occurred.

Explicit commands remain sufficient when the operator selects files and tests.
Native command hooks are the proposed way to attach those reports to edits.
Public bundles would introduce different checker/receipt policies; a custom
watcher, proxy, graph selector or orchestration service is not justified.

The thin adapter addresses three concrete gaps, rather than replacing native
dispatch: Codex's event contract has no complete edited-file list; plain Git HEAD
diff misses later writes to already-dirty files; the current repo-root helper
does not resolve nested cwd through Git. The native event supplies timing and
identity, Git supplies the worktree/file inventory, and the existing test paths
supply the only initial selection rules.

Claude's documented FileChanged/watchPaths and PostToolBatch were considered
before proposing any watcher. Their dispatch and warning visibility in installed
2.1.292 have not been established. This patch installs neither a watcher nor
Claude settings: Grok can also ingest Claude settings and duplicate invocation.
Grok's inspected hook discovery is not proof of a passive user-visible warning.
Those clients are **UNSUPPORTED BY THIS PILOT**, not declared incapable products.
Their explicit-command fallback remains available. Do not add a proxy if a
client lacks a non-continuing warning channel.

## Narrow contract checks and source pins

These are orientation/compatibility checks, not swarm-retained adoption evidence.
Sources and earlier public comparisons still require R5 treatment before adoption.

- [Codex hooks](https://learn.chatgpt.com/docs/hooks), checked 2026-11-03:
  systemMessage is a UI/event-stream warning; PostToolUse includes nonzero Bash
  exits. Stop block/exit 2 requests continuation. A continue:false PostToolUse
  response can replace output. The candidate emits neither control.
- Codex release `rust-v0.160.0` resolves to
  [a956835d020762cb2b570053af06f643a11c0ecc](https://github.com/openai/codex/tree/a956835d020762cb2b570053af06f643a11c0ecc/codex-rs/hooks/schema/generated).
  Its user-prompt/pre-tool inputs require native turn/session/cwd identity;
  post-tool/Stop output schemas include systemMessage. These are a closer
  contract reference than unreleased main schemas. Apache-2.0 LICENSE blob:
  `4606e72e042564097e8780d66c1d4dcb611869bd`. No source copied.
- [Claude hooks](https://code.claude.com/docs/en/hooks), checked 2026-11-03:
  synchronous systemMessage normally warns the user; asynchronous delivery goes
  to model context. FileChanged visibility differs between interactive and SDK
  surfaces. Live documentation does not establish installed 2.1.292 dispatch.
- [Grok hook manual at 2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-pager/docs/user-guide/10-hooks.md):
  Claude/Cursor compatibility settings are merged; post-tool feedback/output
  replacement and Stop continuation are different mechanisms from a passive
  warning. This source pin is not installed 1.0.46 build identity.
  Apache-2.0 LICENSE blob: `90b1793cf8eb2d6444863591e8405ecc707dc62d`.

Installed-version observations from the earlier package are reused; no new model
session, native event invocation, trust grant or provider request was made.

## Selection, ordering and conservative outcomes

1. Native UserPromptSubmit establishes the current turn's baseline. Resolve event
   cwd with Git top-level and verify Argus markers **and the adapter's checkout**.
   Root/nested cwd must select the same worktree. Missing/mismatched identity
   reports UNVERIFIED; there is no principal-checkout fallback.
2. Inventory all tracked paths (including deletions) and nonignored untracked
   paths with NUL-delimited Git output, then hash file contents. A snapshot
   comparison, not command text or an edit-tool filename hint, selects every net
   changed path. Already-dirty second edits, added files and rename-as-delete/add
   remain observable. Outside paths, symlinks, submodules/unreadable files are
   unverified. Ignored files and changes reverted entirely between snapshots
   are named coverage limits.
3. PreToolUse pairs native call IDs; PostToolUse reconciles even a failed shell
   write. Codex documents nonzero Bash post events. Missing post events are
   reconciled at the next pre event or Stop. Overlapping calls defer assurance;
   unmatched/missing calls remain unverified. The adapter never parses tool
   command text. It cannot prove a background shell process has finished:
   **every observed Bash call retains SHELL_BACKGROUND_COMPLETION_UNPROVEN**.
   Changes after Stop and outside this worktree remain outside coverage.
4. Run reports sequentially inside one handler: pinned Ruff availability/report,
   types UNCONFIGURED, then focused tests at Stop. Independent matching handlers
   in the native client need not be sequential. Identical post-check inputs
   reuse lint at Stop; focused tests run only at Stop.
5. Ruff must already resolve as exactly 0.17.3. Missing/wrong version is
   UNVERIFIED; no installation/network resolution is performed by the adapter.
   The reused command is `ruff check --no-fix --no-cache --select E4,E7,E9,F --output-format concise -- <paths>`.
   F401 reports an unused import and never removes it. There is no formatter,
   fix, add-noqa or project checker configuration in the patch.
6. Types report **UNCONFIGURED / NO_APPROVED_PROJECT_TYPE_BASELINE**. No checker
   or implicit basedpyright/mypy baseline is selected. An individual command
   PASS never makes the overall report PASS while this remains unresolved.
7. The only initial mapping is repo_root.py to test_repo_root.py plus
   test_verify_gate.py, verify_gate.py to test_verify_gate.py, and the proposed
   adapter to its proposed tests. Changed test_*.py files select themselves.
   No dependency graph is inferred. Unknown modules, dynamic/shared fixtures,
   configuration, deleted tests, missing mapping and empty selection with changes
   are UNVERIFIED and give `uv run pytest -q` as the full-suite fallback.
   Paths, mapping reasons, selected tests/node paths and diagnostics are reported.
8. Focused pytest uses the existing Windows .venv interpreter, -B and disabled
   pytest cache; it does not synchronize/install dependencies. Exit 0 alone,
   zero tests, only skips, no summary, collection errors, unreadable output and
   timeout cannot PASS. For exit 0, only the final nonempty line can supply a
   recognized pytest result summary, optionally framed with equals signs. It
   must contain a positive passed count, no positive failed/error count and no
   duplicate result categories. Embedded/historical counts and a historical
   pass followed by a skipped/empty/non-summary result cannot satisfy that rule.
   Assertion exit 1 is FAIL. This is deliberately narrower than the full gate's
   progress fallback and does not replace that gate.
9. A 30 s focused cap is proposed from the existing 6.084 s wall observation;
   it is a review allowance, not a percentile or reliability claim. Ruff's
   10 s cap is provisional because no lint latency was measured. Native outer
   timeout is 120 s, also unqualified. Windows taskkill /T /F is a cleanup
   request; timeout remains UNVERIFIED / REQUESTED_NOT_PROVEN. Actual descendant
   termination and native warning on outer timeout must pass before activation.
10. Snapshot again after checks and compare the full receipt's hash before/after.
    Any changed input or receipt invalidates assurance. Focused checks never
    invoke verify_gate.py, set VERIFY_ARGS, reset collection counts, restore a
    receipt, or replace the final full-suite obligation.

The minimal bookkeeping is one state file per native session/agent in the
**worktree-private Git directory**, under argus-warn-pilot/<hashed-key>/state.json.
It retains content digests, turn, paths, stages/commands, times, outcomes and
receipt hashes. This is a proposed diagnostic cache, not a seal or full-suite
receipt. It uses an exclusive mkdir lock; contention/stale locks warn and fall
back to explicit commands, with no autonomous cleanup or background retry.

Freshness is keyed to complete input hashes, selected paths, pending calls and
coverage gaps. Repeated unchanged failure is REPEATED_FAILURE, never PASS, and
does not rerun the same check. A new edit invalidates it. State includes the
expected event-contract version; actual client version must be captured by the
future native trace, since it is not in the event payload.

## Warning and continuation boundary

Only `{}` or `{"systemMessage":"..."}` is emitted, always with exit 0.
No block/deny, continue flag, additionalContext, output replacement, async
handler, background worker or model request is emitted. Repeated Stop and
stop_hook_active never cause this pilot to request continuation. Other existing
handlers retain their own behavior; their inventory is required before activation.

The proposed Windows command resolves its launcher from Git root, including
nested cwd, and starts PowerShell hidden. Its syntax was parsed without running
it. Real stdin inheritance, shell quoting, warning visibility, native event
source/trust and native timeout/crash presentation are **not established**.
If a target cannot show the warning without continuation, mark that surface
UNSUPPORTED and use the explicit commands. Silence is never success.

## Future validation, after explicit approval

The patch is not to be applied merely to complete this document. The standalone
Python unit check has now been exercised in isolation, as recorded below. These
commands remain examples for a later approved checkout, not the exact isolated
commands already recorded in the evidence:

```powershell
# Offline candidate tests; fixture/manual calls are not native dispatch.
uv run --locked --offline --no-sync python -B -m pytest -q -p no:cacheprovider tests/test_workflow_warn_pilot.py

# Existing explicit focused fallback for the root/gate helpers.
uv run --locked --offline --no-sync python -B -m pytest -q -p no:cacheprovider tests/test_repo_root.py tests/test_verify_gate.py

# Final full-suite obligation after the last actual implementation edit.
uv run pytest -q
python scripts/verify_gate.py
```

Do not run a focused selection through VERIFY_ARGS or write gate-last.json.
Record receipt existence/hash before and after each focused exercise; equality
is required. Preserve the full gate's summary/progress parsing and collection
tripwire. Its exit code alone is not a green result.

| Native exercise | Required positive evidence | Required negative evidence |
|---|---|---|
| Root and nested cwd; two worktrees | Same native worktree/root and correct local script in each case | Cross-worktree/stale launcher rejected; no principal fallback |
| Multi-file edit, dirty second edit, add/rename/delete | Complete affected-path union with hashes | Read-only/non-Python edit never represented as verified Python |
| Failed shell write and missing post event | File effects retained at post/next pre/Stop | No command-text parser; unfinished/background work remains unverified |
| First unused import, then its use | Import survives both edits; second report fresh | F401 causes no automatic edit or deletion |
| Known lint defect / missing Ruff / types | Named command and exact diagnostic | Wrong/missing Ruff unverified; types stays UNCONFIGURED |
| Added test, mapped test, failing assertion | Selected test paths and mapping reason; FAIL shown | Unknown/shared/config, empty, zero collection, collection error, timeout never PASS |
| Repeated Stop / active flag / later edit | Zero pilot-requested continuations; no unchanged rerun | Repeated failure stays failure; stale result invalidates |
| Check-time concurrent edit / receipt mutation | Changed inputs detected; original full baseline retained | A focused result cannot authorize a full-suite claim or reset baseline |
| Native trust, missing Python/script, crash, lock, timeout | Actual native trace and warning visible to the user | Untrusted/disabled handler or silent failure is unsupported, not protected |
| Timeout descendants on Windows | Child PIDs demonstrably gone; receipt/source hashes unchanged | Cleanup request alone is insufficient |
| CLI vs desktop/hosted/external editor | Separately measured surfaces only | No extrapolation of CLI success to another client or outside writes |

Capture actual client/build, native source/trust, payload, turn/call/worktree,
selected hashes, command start/end, collection/result, visible warning and
continuation count. An offline test, parser result or manually fed JSON does
not establish any of those native-dispatch claims.

## Evidence delivered now

[native-warn-pilot.validation.json](native-warn-pilot.validation.json) binds the
exact patch/candidate hashes and static validation. Both proposed patches pass
`git apply --check`; candidate Python parses, candidate JSON parses and the
Windows inner command has zero PowerShell parser errors. These are static
checks, separate from the subsequent two-Python-file unit execution below.
Active instruction/config/gate/dependency hashes are unchanged; missing files
and the missing local gate receipt remain missing.

The outer staged-document whitespace check flags blank context-line spaces in
the byte-preserved governance diff. These are retained, not normalized. The
combined proposed patches still pass git apply --check --whitespace=error-all;
that check evaluates their target changes rather than their literal storage.

No unchanged-code suite or manual CI rerun was performed. Automatic GitHub CI of
the documentary package is separate from the isolated candidate tests. The earlier 14 focused tests and
1,458-pass full suite belong to the pre-existing proposal observations; they
do not validate this candidate. No native dispatch, startup-token count,
effective protection, activation, merge or issue closure is claimed.

Static review found that the earlier candidate searched for a passed count
anywhere in output. The proposed parser and its proposed cases now require the
terminal summary described above. That finding was by inspection; the original
unanchored parser was not executed for a red/green reproduction. The added cases
cover normal plain/framed summaries, embedded/historical text, a later skipped
or zero-test result, missing/unreadable summaries and contradictory counts.

## Subsequent isolated Python verification

[native-warn-pilot.offline.json](native-warn-pilot.offline.json) retains the
frozen inputs, both complete normalized outputs, original raw-output hashes,
commands, times and before/after controls. Only scripts/workflow_warn_pilot.py
and tests/test_workflow_warn_pilot.py were extracted. No AGENTS, client hooks,
configuration or full diff was applied, and the project copies remain absent.
The existing interpreter was Python 3.14.7 with pytest 9.1.1; dependencies were
not installed or synchronized. Plugin autoload and inherited pytest/Python
overrides were disabled; the isolated root/temp directories are explicit.

The first native pytest process returned 1: **41 passed, 1 failed**. The sole
failure was the expected order of the two coverage gaps: the adapter already
returns canonical sorted gaps, while one test expected the inverse order.
Only that test expectation changed. Both required gaps and strict list equality
remain; no assertion was removed or weakened, and no skip/xfail was added.
The adapter bytes did not change. Only the affected node was rerun: native
pytest returned 0, **1 passed**. No final whole-candidate-suite rerun is claimed.
All 21 terminal-summary cases passed in the original full unit run.

Both extraction versions are identified separately. Source Python bytes match
their respective frozen diff; no fixture/path variant was substituted. Public
command paths use placeholders and logs normalize CRLF/CR to LF, with original
raw hashes retained. Thirteen active control hashes are identical before/after.
Types remain UNCONFIGURED. Mocked unit paths and timeout cleanup do not establish
native dispatch, visible warnings, real descendant termination or protection.

## Entry-specific native route, without activation

The earlier attribution that both npm and app entries were the alpha was too
broad: generic invocations had not pinned the executable. Direct resolution
finds npm package/platform binary 0.160.0 and a separate app-bundled
0.166.0-alpha.5.1. No cause or change date is established. No client changed.
The existing npm-native binary matches the official 0.160.0 standalone artifact:
`fdda5fa3cf3fb3d000b876720742857676293e4315e4b045fae6f8bd7e866d1d`.

Reuse that fixed 0.160.0 route and the unchanged candidate. The app binary has
a valid OpenAI signature but differs from its standalone release asset; the
reason is unknown and no app/source byte equivalence is claimed. Six selected
hook schemas and the output-parser source agree across the official source
pins; discovery/command-runner sources differ, so overall equivalence is not
inferred.

The live state database has 62 applied migrations versus 58 embedded in
0.160.0. That alone does not invalidate the route: its runtime migrator
explicitly ignores newer applied versions, still validating known checksums.
The current history header is paginated and identity-matched; 0.160.0 includes
a paginated-history path. Complete decoding/replay and checksum validation
were not executed, so compatibility is a conditional route, not a passed test.

For a valid explicit UUID, 0.160.0 routes to thread/resume and propagates its
error; the None branch can create a thread. Future use must therefore specify
this exact current UUID, never a name/last/empty lookup, and explicitly preserve
its recorded cwd/model/effort. The app must be idle with no competing execution.
No native resume, hook/trust activation, migration, new chat or model turn was
performed. After separate material approval, the first native proof must retain
the same UUID/settings/history mode, then exercise the bounded edit/warning
case. Any replay failure or mismatch ends the attempt without repair/fork.
The compatibility record retains the positive/negative criteria. The existing
AGENTS proposal remains independently pending.

# Exhaustive project AGENTS.md clause map

Reference: `85a178aa1f900596fe10f6f42dd6cd390204f0bf`, 141 lines.
Only project `AGENTS.md` is classified; global/user guidance is not copied.
Repeated clauses are mapped separately so nothing disappears through deduplication.

Classes: **check** = an existing runnable mechanism checks a stated subset;
**candidate** = a testable invariant with no demonstrated end-to-end control;
**judgment** = requires interpretation/authority/evidence assessment;
**historical** = version/incident context retained with its limits, not a removal.
Mixed clauses list both. A check is not blanket enforcement.

Coverage: **P** = project policy for every agent, contingent on instruction loading;
**Gd** = Grok configuration discovered in this worktree, not runtime invocation;
**U** = script/unit checks run explicitly, independent of agent runtime;
**C? / L? / A? / H?** = Codex CLI / Claude CLI / desktop app / hosted coverage unproved.
All existing rules stay at root; `root+clarify` is the exact proposed change.
No nested/skill move is proposed while loading evidence is incomplete.

Evidence abbreviations: **AG** = current `AGENTS.md`; **WF** = `.grok/hooks/workflow.json`;
**CFG** = `.grok/config.toml`; **VG** = `scripts/verify_gate.py`;
**GT** = `scripts/guard_tests.py`; **IC** = `scripts/guard_issue_close.py`;
**IT** = `scripts/guard_issue_create.py`; **RR** = `scripts/repo_root.py`;
**OBS** = `observations.json`; **CON** = `CONTRIBUTING.md`.
Source line spans identify the original clause, not a measured behavioral guarantee.

| ID / original location | Rule / classification | Existing or candidate check; scope | Destination | Command / trigger | Agent coverage | Retained why | Removal evidence |
|---|---|---|---|---|---|---|---|
| C1 AG:5 | Never read >500 lines in one call; candidate | Tool-output size could be checked; none registered | root | Every file read, bounded ranges | P; C?/L?/A?/H? | Keep context bounded | None; retain |
| C2 AG:6 | Use context search/range reads; judgment | Tool choice and bounded read inspection | root | `rg -n -C N`, offset/limit | P | Avoid whole-file context floods | None; retain |
| C3 AG:7 | Large run/artifact JSON only selected Python fields; candidate | No registered read gate | root | `python -c` field extraction | P | Multi-MB payloads are not useful prompts | None; retain |
| C4 AG:8 | Multiple large files need explicit confirmation; judgment | Authority cannot be inferred from file count alone | root | Before additional large-file reads | P | Keep large-read scope explicit | None; retain |
| M1 AG:14–16 | Label mechanism versus policy; judgment | Audit declarations against actual runtime | root+clarify | Client/version/trigger evidence | P; OBS | A statement is not a control | None; preserve and narrow claims |
| R1 AG:20–21 | Repair broken verification first; judgment | Suite/gate diagnostics | root | Before trusting later evidence | P | Unreliable measurement cannot verify work | None; retain |
| R2a AG:23–24 | Grok hooks require trust; check | Native project trust; WF discovery | root+clarify | `grok inspect --json` | Gd; other clients separate | Skipped hooks cannot protect anything | None; clarify client scope |
| R2b AG:24 | Each worktree trust must be checked; check | Inspect actual cwd and source, not parent assumptions | root | Before a Grok job | Gd | Worktree is a distinct execution context | None; retain |
| R2c AG:24 | Require projectTrusted and project source; check | Inspect selected JSON fields | root | `grok inspect --json` | Gd | Trust + discovered handler are prerequisites | None; invocation still pending |
| R3a AG:26–27 | State a success criterion before code; judgment | Review task/acceptance sentence | root | Before coding | P | Clarifies observable outcome | None; retain |
| R3b AG:29 | Plan large/uncertain changes; judgment/check | Grok native edit-tool gate; shell/MCP not thereby gated | root+clarify | Native plan mode, client-specific proof | P/Gd; C?/L?/A?/H? | Review before material writes | Current official plan docs bound mechanism; do not delete policy |
| R4 AG:31–32 | Ask on ambiguous issue before writing; judgment | No automatic semantic ambiguity check | root | When interpretations change outcome | P | Avoid discarded implementation | None; retain |
| R5a AG:36–37 | Decision/issue/commit evidence through swarm; judgment | Run artifacts and verifiable contracts; no general authoring guard | root | Before factual adoption/publication | P | Search assertions lack retained contract | None; retain |
| F1 AG:39–40 | Each run tied to Argus issue/question/decision/evidence/acceptance; judgment | Intake/issue review; no universal automatic gate | root | Before new run | P | Spend must answer the concrete issue | None; retain |
| F2 AG:40 | No unrelated test load; judgment | Scenario-to-issue assessment | root | Before a canary/research run | P | Convenient material can miss behavior | None; retain |
| F3 AG:40 | Keep paused design-law runs paused and preserve results; judgment | Explicit authorization + artifact retention | root | Before selecting prior/new material | P | Preserve work without restarting prohibited scope | None; retain |
| F4 AG:42 | Inspect code/decisions/contracts/validators first; judgment | Repository evidence review | root | Before build/extension | P | Reuse before reinvention | None; retain |
| F5 AG:42 | Compare native/current official/maintained public implementations; judgment | Source and compatibility/license review | root | Before choosing approach | P | Native reuse may remove complexity | None; retain |
| F6 AG:42 | Record alternatives/sources/compatibility/maintenance/license/reuse/gap; candidate | Reviewable decision record; no automated completeness check | root | Adoption proposal | P | Make decision auditable | None; retain |
| F7 AG:42 | Absence is not proof; internal opinions do not replace external comparison; judgment | Search limits and source quality assessment | root | Negative search result | P | Prevent unsupported novelty claims | None; retain |
| F8 AG:44 | Seek evidence against; allow reuse/adapt/no-build/open; judgment | Review claims and counterevidence | root | Research design/result | P | Avoid predetermined build decision | None; retain |
| F9 AG:44 | Fit profiles/focus/instructions to question; judgment | Compare request with issue | root | Before launch | P | Relevant evidence requires relevant workers | None; retain |
| F10 AG:44 | Heavy-web material unreliable until retained swarm verification; judgment | Retained sources/contracts, not old survey alone | root | Reusing that material | P | Discovery is not verification | None; retain |
| F11 AG:44 | Reuse current evidence; prefer offline diagnosis/replay when sufficient; judgment | Currency and behavior coverage review | root | Before another provider call | P | Avoid unnecessary new runs | None; retain |
| F12 AG:46 | Canary exercises actual issue and gates; judgment/check | Behavior-specific offline/live evidence | root | Before run-output claim or merge | P/U | A report about the system is not its test | None; retain |
| F13 AG:46 | Comparable reference after topic/material/config change; judgment | Compare reference metadata and inputs | root | Before improvement claim | P | Avoid uncontrolled comparisons | None; retain |
| F14 AG:46 | Do not compare unrelated old design-law runs as control pair; judgment | Scenario equivalence assessment | root | Before comparison | P | Different task is a confound | None; retain |
| F15 AG:46 | Record marginal benefit and cost before provider call; judgment | Pre-call evidence/cost rationale | root | Each new provider call | P | Cost must buy decision-relevant evidence | None; retain |
| F16 AG:46 | 80% weekly ceiling, not target; no autonomous loop/purchases; judgment | Quota and authorization assessment | root | Before spending/loop/purchase | P | Budget ceiling does not grant authority | None; retain |
| F17 AG:46 | Update issue with evidence/decision/limits/status; candidate | Issue read-back; no general completeness gate | root | At material outcome | P | Durable public technical record | None; retain |
| F18 AG:46 | Do not close for source count/self-declared improvement; judgment | Full criteria assessment | root | Issue closure decision | P | More activity is not solved behavior | None; retain |
| R6a AG:48–49 | Delegate when justified; judgment | Task independence/context/review assessment | root | Before delegation | P | Parallelism must help outcome | None; retain |
| R6b AG:51 | Maximum subagent depth 1; check | Described Grok product boundary; other runtimes differ | root+clarify | Subagent spawn | Gd; C?/L?/A?/H? | Do not overclaim portable product limits | None; qualify mechanism |
| R7 AG:53–54 | Test first then implementation; judgment | Diff/chronology and observable contract | root | Behavior change | P/U | Test should express intended behavior | None; retain |
| R8 AG:56–57 | Instrument after two failed hypotheses; judgment/historical | Failure count and measurement plan | root | Second failed hypothesis | P | Measure instead of cycling guesses | No evidence to remove rationale |
| R9 AG:61–62 | Suite and Stop gate, not summary; check | WF registers VG; fail-open/caps/no invocation proof | root+clarify | Grok Stop; explicit final suite elsewhere | Gd/U; C?/L?/A?/H? | Green requires actual verification | Docs/native boundary disproves universal guarantee, not suite rule |
| R10a AG:64–65 | Flaky fix needs 20 green repetitions; check | VG VERIFY_REPEAT; targeted suite must stay honest | root | `VERIFY_REPEAT=20 python scripts/verify_gate.py` | P/U/Gd | One pass misses races | None; retain |
| R10b AG:65 | No skip/xfail/delete to make green; check/judgment | GT content + CFG shape + VG collected tripwire, with gaps | root | PreToolUse and final suite | P/Gd/U; C?/L?/A?/H? | Keep tests as measurement instrument | None; retain |
| R11a AG:67–68 | max_turns/no_progress is not verified completion; check | WF StopCancelled → log_gate_ceded | root+clarify | Grok cancellation reasons | P/Gd/U | Gate may never run | None; qualify Grok event |
| R11b AG:68 | Record cession and resume verification; check/judgment | `.grok/gate-ceded.jsonl`, bounded continuation | root | Cancellation; explicit resume | P/Gd/U | Recover missing verification, not claim completion | None; retain |
| L1 AG:70–77 | Bounded Grok turns chained with resume; judgment | CLI help establishes syntax, not result | root | Documented `grok ... -p`, `grok -c ... -p` | P/Gd | Turn-limit ending can bypass Stop | None; retain |
| L2 AG:79 | Prompt is immediate -p value; historical/check | Installed `grok --help` | root | Command construction | Grok CLI | Prevent parser abort | Current help supports syntax; no removal |
| L3 AG:81–83 | Hidden yolo alias observation for 1.0.5; historical | Current web CLI docs name alias; version-stamped old measurement | root | `grok --help` | Grok CLI | Historical compatibility gotcha | No runtime replay; retain dated scope |
| L4 AG:84 | Headless plan mode exists; check | Installed help exposes --permission-mode plan | root | `grok --help` | Grok CLI | Do not treat planning as TUI-only | None; retain with R3 qualification |
| L5 AG:85 | max-turns headless-only observation; historical | Current help lists option; TUI behavior not exercised | root | Version-specific behavior check | Grok CLI | Avoid assuming TUI limit applies | No current TUI evidence; retain historical scope |
| V1 AG:89–93 | Inspect effective config/warnings; check | Selected native inspect output | root | `grok inspect --json` | Gd | Distinguish config on disk from discovery | None; retain |
| V2 AG:94 | Suite via VG; check | VG output parser/receipt; explicit CON command also required | root+clarify | `python scripts/verify_gate.py`; `uv run pytest -q` | U/Gd | Test evidence, not narrative | None; add focused example and full-suite boundary |
| V3 AG:95 | Repeat flaky verification; check | Same R10a | root | VERIFY_REPEAT=20 | U/Gd | Repetition exercises intermittent failure | Duplicate retained, not independently removed |
| V4 AG:96 | Read cession record; check | log_gate_ceded | root | Selected JSONL fields | U/Gd | Missing gate remains visible | None; retain |
| V5 AG:97 | Verify swarm artifacts, not launcher report; judgment/check | Artifacts/contracts | root | Post-run inspection | P | Outcome evidence survives narration | None; retain |
| G1 AG:99–101 | Parse pytest summary, else complete bar, else block; check/historical | VG leer_resumen/cuenta_recogidos + tests | root | Full verification | U/Gd | Cleanup exit failures differ from test failures | No proof historical cleanup persists; parser rule retained |
| G2 AG:103–105 | Dangerous Git hook; check | Global source discovered for Grok; content/enforcement not revalidated | root+clarify | PreToolUse Git commands | P/Gd; C?/L?/A?/H? | Avoid destructive history/main writes | None; scope and gaps retained |
| G3 AG:107 | Commit audited by diff, green not usefulness; judgment/historical | Diff review + real behavior evidence | root | Before commit/merge | P | Prior green fixes did not deliver claims | No evidence to remove rationale |
| G4 AG:109 | Run-output changes need canary; other changes suite; judgment/check | Behavior canary + CON suite | root | Before merge | P/U | Demonstrate effect beyond authored tests | None; retain |
| G5 AG:111 | Maintainer authority separate from mechanisms; judgment | Identity/scope authorization | root | Merge/close decisions | P | A green test grants no authority | None; retain |
| G6 AG:113 | Deny reopen and gh api issue/pull routes; check | CFG listed command shapes; read CLI routes remain allowed | root | PreToolUse permission matching | Gd; other clients unproved | Avoid bypassing explicit issue workflow | None; retain |
| G7 AG:114 | Guard PR/commit autoclose words; check | IC + tests; use Refs/See | root | `gh pr create/edit/merge`, `git commit` | P/Gd/U; C?/L?/A?/H? | GitHub ignores natural-language negation | None; retain |
| G8 AG:115 | Grok MCP envelope/matchers and issue guards; check/historical | WF, IC/IT input parsing; dated observation | root+clarify | Grok PreToolUse MCP names | Gd/U; cross-client schema unproved | Actual wire shape matters | None; do not copy schema assumptions |
| G9 AG:117 | GraphQL/granular/inherited connector gaps; judgment | Explicit scope documentation, no complete boundary | root | Alternative GitHub paths | P | Honest gaps avoid false protection | None; retain |
| G10 AG:119 | Issue creation label/template, failed run err/* route; check/judgment | IT + template files + tests | root | `gh issue create`, matching MCP | P/Gd/U | CLI bypasses web template enforcement | None; retain |
| T1 AG:121–123 | Never disable gate/test instrument; judgment/check | CFG/GT/VG subset; broad action permission yields to explicit task limits | root | Every edit/action | P/Gd/U | A fake green destroys verifiability | None; retain; no added authority here |
| T2 AG:125–127 | Native deny shape and command list; check | CFG exact patterns, not arbitrary filesystem writes | root+clarify | Covered Grok tool names/commands | Gd/U; C?/L?/A?/H? | No crashing hook needed for simple path shapes | None; avoid cross-client guarantee |
| T3 AG:128 | Content guard for edits/Write before-state; check | GT evaluate + tests; MultiEdit/patch payload coverage not complete by name alone | root | Edit/Write/MultiEdit matches | Gd/U; C?/L?/A?/H? | Content distinguishes fixture from disabled tests | None; existing gaps retained |
| T4 AG:128 | skipif intentionally denied; legitimate maintainer edit; check/judgment | GT pytest.mark.skip prefix | root | Content edit containing skipif | P/Gd/U | skipif(True) is the same bypass | None; no skipif added |
| T5 AG:128 | Shell write patterns, not parser; fail-open hooks; check | GT evaluate_bash + tests | root | Literal redirection/tee/open/heredoc paths | Gd/U | Name scope instead of promising total coverage | None; retain |
| T6 AG:129 | Collected count cannot drop; check | VG baseline max + tests | root | Full gate receipt comparison | U/Gd | Catch unenumerated test reductions | None; retain |
| T7 AG:129 | Maintainer accepts legitimate reduction; receipt protected/gap; judgment/check | CFG Edit/Write/rm shapes; shell > only hook coverage | root | Receipt mutation | P/Gd/U | Baseline changes require explicit human judgment | None; retain |
| T8 AG:131 | Disk MCP/editor/variables/internal writes outside layers; judgment | No complete registered check | root | Such write routes | P | Shape/content heuristics have bypasses | None; retain |
| T9 AG:131 | Flaky subagent keeps shell, writes still guarded subset; check/judgment | Agent config + CFG/GT matching | root | Subagent shell measurements | Gd/U | Measuring races needs execution, not unchecked writes | None; retain |
| T10 AG:133 | Ask maintainer before test removal; judgment | Explicit human authorization | root | Proposed removal | P | Legitimate reduction is not automatic | None; retain |
| A1 AG:135–137 | Contributor cannot merge/close/delete receipt/add skipif; judgment | Authority; separate native checks subset only | root | Sensitive maintainer actions | P | Authorization belongs to maintainer's agents | None; retain |
| A2 AG:139 | Authorized own commit/push/merge through PR, --merge; no --admin/main push; judgment/check | Git workflow/global guard subset | root | `gh pr merge N --merge` | P/Gd | Review/integration boundary persists | None; retain |
| A3 AG:139 | Merge needs integrated effect and canary if outputs change; judgment/check | Criteria + suite + appropriate behavior evidence | root | Merge readiness | P/U | Authored tests alone can miss useless change | None; retain |
| A4 AG:140 | Close only all criteria against integrated suite/canary; judgment | Issue checklist read-back | root | Closure decision | P/U | Partial PR is not complete issue | None; retain |
| A5 AG:140 | Explicit close with evidence, then state/closedAt readback; check/judgment | `gh issue close ...`; `gh issue view ... --json state,closedAt` | root | Authorized final closure | P | Avoid accidental keyword closures and confirm result | None; retain |
| A6 AG:141 | Maintainer personally edits legitimate skipif/removal/receipt deletion; judgment | No agent self-authorization | root | Any such proposed exception | P | Green is not permission to change instrument | None; retain |

No stale rule removal is recommended. Historical counts and version-specific
claims remain context, with proposed client-scope corrections. A semantic audit
can later justify a removal using actual conflicting sessions/behavior, not a
line-count target. The table itself is not an automatic rule-enforcement check.

# Repository instructions

## CRITICAL CONSTRAINTS (always apply, never summarize away)

- NEVER read a file longer than 500 lines in one call.
- Always use grep with context, or Read by range (offset + limit).
- Run and artifact JSON (3–7 MB) is queried only with `python -c` printing specific fields. Never Read the whole file.
- If you need more than one large file, ask for explicit confirmation first.

---

## The law

Eleven rules. Each one names the mechanism that enforces it, when it has one. A rule without a mechanism is an intention, not a control — and this repository exists because that difference matters.

Rules backed by a Grok or repository mechanism are marked as such. The others are policy of this project: follow them the same way, but do not present them as if the product imposed them.

### Order and understanding

**R1 · The law sets the order, not the agent.**
A broken gate comes first. Later work cannot be verified while the instrument that measures it is unreliable.

**R2 · An untrusted folder silently skips the hooks.**
Hooks in `.grok/hooks/` run only when the folder is listed in `~/.grok/trusted_folders.toml` (`grok --trust` or `/hooks-trust`). Without trust they do not fail and they do not warn: they simply do not exist. **Each worktree is a different folder: add it to `trusted_folders.toml` before launching grok in it.** Check `grok inspect --json` that `projectTrusted` is `true` and that the hooks appear with `source: project` before trusting them.

**R3 · Work against success criteria, not imperative steps.**
Before writing code, say in one sentence what has to be true at the end. If you cannot write it, you do not yet understand the task.

For a large change or one whose scope is doubtful, use **plan mode** (`/plan`): outside `plan.md`, edits **are rejected even under `--yolo`**. That is a real write block, not an intention — the only way in this product to guarantee that code is not touched before the plan is agreed.

**R4 · An ambiguous issue → ask before writing.**
Picking an interpretation and proceeding produces work that has to be thrown away. Asking costs one turn.

### Research and code

**R5 · What goes into an issue, a commit, or a decision comes through the swarm MCP.** *(project policy, not the product)*
`web_search` and `web_fetch` are on and you may use them to orient yourself — read an error page, check an API signature. The distinction is not the tool. It is what the result is allowed to support: a swarm run leaves sources, claims, and a verifiable contract; a search leaves an assertion of yours. Either is fine for orientation. For a decision, the swarm.

**Run focus (maintainer, 2026-09-12; policy, not an automatic gate).**
Every new run of this work must improve Argus and be tied to the concrete issue being solved: the open question, the decision the answer would change, the expected evidence, and the acceptance criterion. Do not use an unrelated topic as a convenient test load. The design-law runs stay paused; keep their results, and do not start new runs on that material.

Before building or extending, inventory existing code, decisions, contracts, and validators, and compare native mechanisms, current official documentation, and maintained public implementations that solve the same problem. Record alternatives, sources, compatibility, maintenance and license, possible reuse, and the concrete gap. Not finding something does not prove it does not exist. An external benchmark is not replaced by agent opinions.

Research looks for evidence for and against; it may conclude reuse, adapt, do not build, or leave the decision open. Fit profiles, focus, and instructions to the question. Prior "Heavy web" material is unreliable until the swarm verifies it and retains sources. One search does not oblige another run: reuse evidence that is still current, and prefer offline diagnosis or replay when that is enough.

A canary must exercise the issue's behavior and meet its gates. A report about Argus does not replace that test. If the question, material, or configuration changes, create a comparable reference before claiming an improvement. Do not compare the new topic with the old design-law runs as if they were a controlled pair. Document the marginal benefit and the expected cost before each new provider call. The current ceiling is 80% of the total weekly quota, not a spending target. This policy does not authorize an autonomous run loop or credit purchases. Update the issue with evidence, the decision, limitations, and status. Do not close it because there are more sources, or because an improvement was self-declared.

**R6 · One subagent when the work justifies it.** *(a criterion, not a threshold)*
The cases are: research that would read many files, independent tasks in parallel, a review with a fresh perspective, verification before commit, or a side task that would flood the main context. For a quick fix or dependent sequential steps, the main prompt is cheaper.

The hard product rule: **maximum depth is 1**. A subagent cannot launch another; the call fails with a depth error.

**R7 · Write the test first, then make it pass.**
A test written after the correction tends to describe what the code does, not what it should do.

**R8 · After two failed hypotheses, instrument.**
Stop proposing causes and measure. In this repository, three hypothesis-driven fixes failed against an isolation race; an instrument solved it on the first try.

### Closing

**R9 · The suite decides whether it is finished. Your summary is not evidence.**
Mechanism: the `Stop` hook runs `scripts/verify_gate.py`. If the suite is not green it returns `{"decision":"block"}` and the turn does not end. You cannot skip it, and saying "it is ready" does not change what it returns.

**R10 · A flaky test is shown fixed by 20 green runs.**
`VERIFY_REPEAT=20 python scripts/verify_gate.py`. One green run says nothing about an intermittent test. A flaky test is NOT fixed by marking it `skip` or `xfail`, or by deleting it: the `PreToolUse` hook (`scripts/guard_tests.py`) rejects those edits. Fix the race that causes it.

**R11 · A turn that dies from `max_turns` or `no_progress` does not count as finished.**
Those cases fire `StopCancelled`, not `Stop`: **the gate never ran**. It is recorded in `.grok/gate-ceded.jsonl`. If the turn ended that way, the work is not verified — relaunch it.

**That is why long work is launched this way.** A high `--max-turns` used as a loop is counterproductive: the higher it is, the more likely the turn dies at the limit instead of finishing — and that ending **skips the gate**. The documented form is the opposite:

```bash
grok --yolo --output-format json -p "<bounded objective>"
grok -c --yolo --output-format json -p "continue"     # chains turns
```

Short turns chained with `-c` / `--resume`. Each one ends with its `Stop`, which means the suite ran. A giant turn bets everything on not hitting the limit.

**The order is not cosmetic.** `-p` is `--single <PROMPT>`: the objective is *its value*, not a later positional argument. If you write `grok -p --yolo … "<objective>"`, the parser finds `--yolo` where it expected the text and aborts in a second with `error: a value is required for '--single <PROMPT>'`. Verified on 1.0.5 on 2026-08-27, after the first real run failed that way.

CLI notes, measured on 2026-08-27 against 1.0.5:

- `--yolo` **does not appear in `--help`**: it is a hidden alias of `--always-approve`. It works (`grok --yolo --help` exits 0), but the documented name is the long one.
- Plan mode **does exist headless**, as `--permission-mode plan`. It is not TUI-only, so R3 can be required on a non-interactive run too.
- `--max-turns` only takes effect headless (`-p` / `--single`); the TUI ignores it.

---

## How each thing is verified

| What | With what |
|---|---|
| Which configuration is in effect | `grok inspect --json` (includes `configWarnings`) |
| Whether the suite is green | `python scripts/verify_gate.py` — no output means green |
| Whether a flaky test was fixed | `VERIFY_REPEAT=20 python scripts/verify_gate.py` |
| Whether the gate ever ceded | `.grok/gate-ceded.jsonl` |
| A swarm run | its artifacts, not the report of whoever launched it |

## How the gate reads the suite result

Not by pytest's exit code: on this machine pytest exits with an error even when the tests pass, because its temporary-directory cleanup aborts. The gate decides at three levels: the pytest summary; if there is no summary, the progress bar (`.` pass, `s` skip, `F` fail, `E` error) provided it reached 100%; and if it has neither, **it cannot claim the suite passed** and it blocks with the raw output. Not knowing is not the same as green.

## Git authority (maintainer, 2026-08-28)

What still stops damage is not a sentence in this document. It is the global hook `block-dangerous-git.sh` on `pre_tool_use`: it blocks force-push, a direct push to `main`, and history destruction, and it allows `add` / `commit` / `branch` / `worktree` and `push -u origin feat/...`. That is why merge goes through a PR, not by pushing to `main`.

**What a green suite does not change.** A commit is audited by the diff. A green suite does not mean the work is useful. On 2026-08-27 issue #7 was reported solved in three different turns, with a green suite each time, while BATCHES returned zero claims on real material across four canaries. Each fix was true and none of them was enough.

Hence the rule: **do not merge a change whose effect is demonstrated only by tests you wrote.** If the change affects what a run produces, a canary comes first. If it does not — a refactor, an error message, an intake rule — the suite is enough.

Who may merge, and who may close an issue, is [Maintainer-only](#maintainer-only). The mechanisms below apply to every agent.

- **`[permission] deny` (shape; it cannot fail).** `Bash(gh issue reopen:*)`. Issue #54: also `Bash(gh api *issues*)` and `Bash(gh api *pulls*)` — `gh api -X PATCH …/issues/N -f state=closed` is not `gh issue close`. Reading issues and PRs stays on `gh issue view`, `gh pr view`, and `gh pr diff`. A `gh api …/pulls/50/files` is stopped by the deny even when the hook would allow it.
- **the hook (content; fails open).** `scripts/guard_issue_close.py` watches `gh pr create|edit|merge` and `git commit`. GitHub closes on merge if the title, body, or message contains one of the nine keywords (`close`, `closes`, `closed`, `fix`, `fixes`, `fixed`, `resolve`, `resolves`, `resolved`) followed by a reference — and it does not read negation: the sentence written so as not to close #33 is the one that closed it. With `gh pr create --fill` the hook reads `git log <base>..HEAD --format=%B`. To reference without closing: `Refs #N` or `See #N`.
- **MCP, measured 2026-09-03.** PreToolUse **does** see the calls. `toolName` arrives as `server__tool` (for example `argus-research-swarm__list_profiles`), not as `use_tool`. `toolInput` is the envelope `{tool_name, tool_input}`. Matcher `issue_write|create_pull_request|update_pull_request|merge_pull_request` (unanchored regex: it matches `github__issue_write`). The hook rejects `issue_write` with `state=closed`/`open`, and the three PR tools if the body or message carries a keyword. `guard_issue_create.py` rejects `issue_write` with `method=create` without a template, and `gh api …/issues -f title=`. Grok silently drops a matcher with bare `*` globs.

**Outside those layers:** `gh api graphql` or another route that does not match `*issues*` / `*pulls*`; a GitHub tool whose name does not contain those four literals (for example a granular `update_issue_state`); a GitHub connector a subagent inherits through `mcpInheritance` if its matcher does not name them. A declared limit is a control. An over-declared one is worse than none.

Opening an issue with `gh issue create` does not go through the templates or `blank_issues_enabled` (issue #38). The agent sets `--label type/bug` or `--label type/feature` and the body answers the questions in `.github/ISSUE_TEMPLATE/` (`bug_report`, `failed_run`, or `feature_request`). A failed run with an `err/*` label uses `failed_run`. `scripts/guard_issue_create.py` requires that on PreToolUse. The web UI is already bound; this hook covers the path the agent actually uses.

## The only prohibition

Turning the gate off. Marking a test `skip` / `xfail`, commenting it out, or deleting it makes the suite green without fixing anything, and from then on the work is no longer verifiable. Everything else — writing, deleting, refactoring, running commands, installing, delegating — is allowed without asking.

Three layers, with different scopes. A rule without a mechanism is named as policy, not as a control.

- **`[permission] deny`** in `.grok/config.toml` — what is decided by **shape** (path or command). **It cannot fail**: it wins over `allow` and over `--yolo`, and it executes nothing that can crash. It covers `rm` / `del` / `git rm` / `Remove-Item` on `*test*`; `sed -i`, `mv`, `git mv`, `git checkout * -- *test*`, `git restore` on tests; `Set-Content` / `Out-File` on `*test*`; creating `pytest.ini` / `setup.cfg`; `gh issue reopen`; and `gh api *issues*` / `gh api *pulls*`.
- **the `guard_tests.py` hook** — what requires looking at **content**. Matcher `search_replace|Edit|Write|MultiEdit` **and** `Bash|run_terminal_command`. On a `Write` without `old_string`, the "before" is read from the file on disk. `APAGADORES` includes `pytestmark = pytest.mark.skip`, `pytest.importorskip`, `SkipTest`, and `pytest.mark.skip` without the decorator marker. `skipif` is rejected on purpose (`pytest.mark.skip` is a prefix of `skipif`; a `skipif(True)` is the same door). Adding a legitimate `skipif` is a maintainer edit. In Bash the hook does not parse the shell: it looks for a test path as a write destination (`>`, `>>`, `tee`, `open(..., 'w')`, heredoc). A hook that crashes or times out **fails open**, so it is not trusted with what the native rule already covers.
- **the `verify_gate.py` tripwire** — the receipt `.grok/gate-last.json` stores the number of tests collected (`collected`). If the next run collects fewer, it blocks and names both numbers. It is not a wall: it covers the doors nobody enumerated. Accepting a legitimate reduction means the maintainer deletes the receipt (it is in `.gitignore`). The deny covers `Edit` / `Write` of that file and `rm` / `del` / `Remove-Item` on `*gate-last*`. **Tripwire limit:** a `>` onto the receipt from the shell is seen only by the hook, not by the deny.

**Outside the three layers (policy, not a control):** an MCP server with disk access, an external editor, a test path held in a shell variable, a script that writes tests internally. The agent `.grok/agents/cazador-de-flaky.md` keeps `bash` (it measures by running the suite N times); its write path is covered by the deny and by the hook's Bash matcher.

If a test really has to be removed, ask the maintainer and give the reason.

## Maintainer-only

These authorizations apply only to the maintainer's own agents. A contributor's agent does not merge, does not close issues, does not delete `.grok/gate-last.json`, and does not add a `skipif`.

- Commit, push, and merge your own work without asking turn by turn (authorization dated 2026-08-28). Merge with `gh pr merge <n> --merge`. Never `--admin`. Never push directly to `main`. Do not merge a change whose effect is shown only by tests you wrote. A change that affects what a run produces needs a canary first. If it does not, the suite is enough.
- Close an issue only when every criterion is checked against the integrated changes, the suite, and the canary when the change affects runs (authorization dated 2026-09-10). A partial pull request is not enough. Use `gh issue close N --reason completed --comment "<evidence>"`, include the pull requests and the verifiable results, and confirm with `gh issue view N --json state,closedAt`. That sufficiency rule is project policy, not an automatic hook check. The protections against accidental keyword closes stay in place. The authorized close is an explicit CLI call.
- A legitimate `skipif`, deleting the gate receipt to accept a real drop in `collected`, or deleting a test is a maintainer edit. Do not do it yourself.

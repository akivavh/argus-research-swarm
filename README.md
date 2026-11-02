<!-- mcp-name: io.github.akivavh/argus-research-swarm -->
# Argus Research Swarm

A local, source-first research runtime that your coding agents call over MCP or the CLI. Workers are Grok CLI sessions on the Grok subscription you already have.

**Requires:** Python 3.11–3.14, [uv](https://docs.astral.sh/uv/), and an authenticated Grok CLI. Windows-first; POSIX paths are documented beside each Windows example.

**Limits:** Grok CLI workers only; a Grok subscription or API key ([Grok Build](https://docs.x.ai/build/overview)); no other provider; Windows-first. `/deep-research` is a related first-party workflow whose output Argus does not replace but can retain and verify.

- **Sealed evidence.** Source bytes stay hashed; `verify_run` reports `seal_digest_state: MATCHED` ([After start](docs/operating-model.md#after-start)).
- **Presets park before spend.** A missing owner input stays `WAITING_FOR_INPUT` with no provider call ([Team presets](docs/operating-model.md#team-presets)).
- **Ceiling at intake.** `usage_budget` is estimated before start and closed on `final/run-receipt.v1.json` ([Sizing a run](docs/operating-model.md#sizing-a-run)).

For developers running Claude Code or Codex who want a sealed run, not a chat transcript.

```jsonc
{
  "mcpServers": {
    "argus": {
      "command": "research-swarm",
      "args": ["mcp"]
    }
  }
}
```

No `env` block is required. Auth defaults to the credential from `grok login`, and the isolation root defaults to a per-interpreter directory under the Argus data root. Set `RESEARCH_SWARM_GROK_AUTH_PATH` or `RESEARCH_SWARM_GROK_ISOLATION_ROOT` only to override those paths. [Quickstart (MCP, 10 minutes)](#quickstart-mcp-10-minutes).

## What the runtime does

![Argus Panoptes — watcher of sources](assets/poster.png)

The poster is Argus Panoptes, watcher of sources.

`research-swarm` is a local, durable, source-first research runtime. Any MCP or CLI client — Claude Code, Codex, Cursor, or the command line — drives the same controller, catalog, and archive. Plugins and skills are adapters, not the product.

One swarm, four modes, source-first:

| Mode | Role | Reachable from |
| --- | --- | --- |
| **SINGLE** | One lens, one report | MCP, CLI, and the Python API |
| **BATCHES** | One task, split into declared lots in parallel; a synthesis step reasons over all lots. `lots` are required (`LOTS_REQUIRED`, #181) | MCP, CLI, and the Python API |
| **PANEL** | Same material, different lenses on a frozen topology | MCP, CLI, and the Python API |
| **AUTO** | Discovery: the run grows itself | Python API only (opt-in); MCP and CLI pin a roster |

MCP and CLI clients select SINGLE, BATCHES, or PANEL. Order, mismatch, concurrency, and engine-owned AUTO are in [docs/operating-model.md](docs/operating-model.md).

Social posts and community content can open a lead. They are never enough authority for a claim about the world. If a reference cannot be followed, the run keeps the gap, the cause, and the next possible step. It does not invent a close.


```text
question / signal / URL
→ SINGLE principal
→ discovery of signals and leads
→ visible branches created by the controller
→ BATCHES or PANEL only when they add value
→ search and fetch through to primary documents, papers, repositories, or datasets
→ snapshots + hashes + locators + exact citations
→ contradictions, gaps, and follow-ups
→ evidence ledger
→ synthesis only from the ledger
→ sealed run, reusable from any client
```

That growth path is AUTO under controller-owned topology (`LEGACY_DYNAMIC`),
reachable only from `ResearchService.start_research(...,
allow_controller_owned_topology=True)`. MCP and CLI starts are
`CLIENT_SELECTED`: the roster is the team, and workers cannot add members.
See [docs/operating-model.md](docs/operating-model.md).

Four principles:

1. Every claim binds a source.
2. Honest absence over invented certainty.
3. The topology grows itself (in AUTO, Python API only).
4. Recall canaries decide whether a run is allowed to remember.

A sealed contract freezes the terminal artifact. Absence is recorded in the ledger instead of being papered over. Branch genealogy keeps one logical branch, one physical attempt, and one reusable specialist profile as distinct entities. Profiles are versioned, hash-pinned, with provenance and a usage ledger; an external catalog is seed material, not the short path.

## Team presets

A preset is a frozen roster plus a request skeleton for one topology (currently PANEL), and "team" in `team-preset.v1` is unrelated to the TEAM topology ([issue #60](https://github.com/akivavh/argus-research-swarm/issues/60)).

It expands at intake into an exact `roster.v2` and a full request: four lenses, standing constraints, a 10 M token ceiling, an owner-input questionnaire, and a brief-shaped deliverable. The sealed `request.v1.json` records `preset.preset_id`, `preset.version` and `preset.content_sha256`.

Shipped presets: `everyday-decision` (a purchase: constraints, live prices, cost, verifier); `source-first-question` (primary sources and dated community reports); `capability-audit` (what a named tool can do beyond current usage); `option-comparison` (named options for one purpose); `contract-dispute` (a consumer-contract dispute: statutes and regulator pages, the provider's own terms, dated user outcomes, and a verifier that opens the provider's primary document before accepting a third-party claim).

```bash
research-swarm presets list
research-swarm presets show everyday-decision

research-swarm start --preset everyday-decision --question "..." \
  --owner-input budget="50 EUR" --owner-input location=Germany \
  --owner-input constraints=Standard --owner-input as_of=2026-09-06 \
  --idempotency-key <fresh-key>

research-swarm estimate --preset everyday-decision --question "..."
```

MCP: `list_presets`, `get_preset`, and `start_research(request, idempotency_key, preset="everyday-decision", owner_inputs={...})`. Missing required owner inputs without `--per-case` park the run in `WAITING_FOR_INPUT` before any provider call (`OWNER_INPUT`); `--per-case` dispatches immediately and each missing fact becomes a constraint to answer per case. Losing a non-substitutable preset member after the empty-lens cap parks `PARTIAL_ROSTER` (`accept_partial` or `retry_member`); without a preset the run seals `COMPLETED` with `roster_delivery` and a `ROSTER PARTIALLY DELIVERED` banner. A follow-up turn is `research-swarm continue` / `continue_research` with the prior record. Omitting the ceiling inherits the parent run's explicit `max_total_tokens` in full (not the unused remainder); `continue --max-total-tokens` sets another ceiling and the response warns when the parent's explicit ceiling is not carried.

Author a new preset from [`templates/team-preset.template.json`](templates/team-preset.template.json). Details: [docs/operating-model.md](docs/operating-model.md#team-presets).

## Empty-lens retries

A lens that stops after one turn, returns a plan with no tool receipts, or uses tools and still returns no claims, no gaps, and no retrieved sources is not a finished title, whatever `stop_reason` says. A gap is the explicit nothing-to-report; the title is not. The controller retries that member up to a sealed cap of 5 attempts. The first attempt opens the session. The second attempt resumes the same session. After that cap, a team preset parks `PARTIAL_ROSTER`. A zero-tool plan resumes once, with a host search call of the first starter query that does not depend on the profile; the other starter queries follow as separate calls and the lens then continues its mission. The call is XSearch when the member cannot call WebSearch, or when its mission or starter queries start from X (`x.com`, `twitter`, `from:`, `min_faves:` and similar operators); otherwise WebSearch. If that resume is still empty, later attempts open a new session whose user message is only that call. A preset that is still empty on the fifth attempt reassigns onto a sibling and parks `PARTIAL_ROSTER` if that attempt is also empty. An empty payload that did use tools, on a roster without a preset, still spends the fifth attempt as a reassignment onto a sibling: the new claims are credited to that sibling (`owner_branch_id`), and `roster_delivery` still counts the original member as merged when its branch status is MERGED. The run's usage ceiling is unchanged. The receipt still reports `initial_phase_empty_by_profile_id`.

A merged lens that never called one of its profile's `required_tools` is delivered but not complete: `roster_delivery.required_tool_misses` lists it with code `REQUIRED_TOOL_NOT_USED` and the missing tools, `roster_delivery.complete` excludes it, and `report.md`, the brief and `get_research` (`required_tool_notice`) name each lens and tool.

## Requirements

Python 3.11–3.14, [`uv`](https://docs.astral.sh/uv/), and an authenticated Grok CLI. Windows is the primary operating system; POSIX (Linux and macOS) is supported with the path forms in Setup and MCP. CI runs the suite on `ubuntu-latest` and `windows-latest`, Python 3.13 ([.github/workflows/ci.yml](.github/workflows/ci.yml)). macOS is not in that matrix. The runtime asks for `grok-4.6`; the locally observed backend is recorded separately and is not a silent fallback.

## Security model

1. **Login = authorization.** An authenticated local Grok CLI may run live attempts; no separate spend token by default.
2. **Shared hosts opt in.** Set `RESEARCH_SWARM_REQUIRE_LIVE_TOKEN=1` so only campaign-issued tokens can spend the operator's credentials.
3. **Workers are sandboxed.** Sterile home, `--sandbox read-only`, no local files, no subagents; Sci-Hub is denied in the paper-search MCP allowlist.
4. **Web tools are constrained.** SSRF/private-IP and fetch policy stay host-enforced; prompts do not substitute for mechanisms.
5. **Provenance always.** Material claims need retained sources or an explicit gap; social is discovery only.
6. **MCP is not admin.** Live-campaign and capacity calibration stay CLI/admin surfaces, never MCP tools.
7. **Test fixtures stay gated.** `RESEARCH_SWARM_TEST_MODE` and barriers are for trusted test runners only.

Workers do not read your disk. This is deliberate. To audit local files, use
`local_sources`: the host reads each declared file once, freezes its original
bytes and canonical text with SHA-256 plus capture provenance, and embeds the
text in the worker package. Workers receive content and hashes, never paths;
the read-only sandbox is unchanged.

## Install

PyPI, available after the first release:

```bash
uv tool install research-swarm
```

From a checkout:

```bash
uv sync --extra test
```

Or install the CLI as a tool from this checkout:

```bash
uv tool install .
```

From a checkout, the interpreter is `.venv\Scripts\python.exe` on Windows and `.venv/bin/python` on POSIX.

The archive lives at `%LOCALAPPDATA%\ResearchSwarm` on Windows, or `$XDG_DATA_HOME/research-swarm` / `~/.local/share/research-swarm` on POSIX. Override with `RESEARCH_SWARM_ROOT`.

## Setup

Live Grok workers resolve two paths. When the variables are unset, `RESEARCH_SWARM_GROK_AUTH_PATH` defaults to the credential from `grok login` and `RESEARCH_SWARM_GROK_ISOLATION_ROOT` defaults to `<data-root>/isolation/default-<token>`. The token hashes the interpreter and the checkout (`repo_root`) that seal `config.toml`, so two interpreters, or two checkouts that share one interpreter, do not share one home. A directory already sealed as `default-<interpreter-hash>` keeps serving the checkout in that file; it is not rewritten. The data root is `%LOCALAPPDATA%\ResearchSwarm` on Windows and `$XDG_DATA_HOME/research-swarm` or `~/.local/share/research-swarm` on POSIX. `RESEARCH_SWARM_ROOT` overrides that root. Set either variable to replace its default.

| Variable | What it is | Windows default | POSIX default |
| --- | --- | --- | --- |
| `RESEARCH_SWARM_GROK_ISOLATION_ROOT` | A writable directory the engine seals as the worker home. It is not your interactive Grok config. | `%LOCALAPPDATA%\ResearchSwarm\isolation\default-<hash>` | `$HOME/.local/share/research-swarm/isolation/default-<hash>` |
| `RESEARCH_SWARM_GROK_AUTH_PATH` | A **reference** to the Grok credential file. Authentication bytes are never copied or serialized; Grok's credential manager consumes the path. | `%USERPROFILE%\.grok\auth.json` | `$HOME/.grok/auth.json` |

`research-swarm doctor` reports which values are defaults and which are explicit. When the default credential is not a regular file, doctor fails and names that path, and intake rejects the start with `MISSING_ISOLATION_CONFIG` before a run exists.

Git worktrees: launch from the checkout that should run. The detached supervisor inherits that cwd (`Win32_Process.Create` `CurrentDirectory` on Windows) so `python -m research_swarm` does not silently pick up the editable install's tree. If the supervisor's engine identity does not match the snapshot sealed at creation, the run stays `QUEUED` with `ENGINE_IDENTITY_MISMATCH`. Details: [docs/operating-model.md](docs/operating-model.md#worktrees-and-the-editable-install).

Mutating operations require a fresh `idempotency_key`. Closing the stdio process does not stop a run. A terminal run is sealed and immobilized; blocked and failed runs are archived too.

## Command line

```bash
research-swarm capabilities

research-swarm start \
  --question "What is the primary source for X?" \
  --deliverable "A source-bound brief" \
  --local-source "C:\path\to\audit.canvas" \
  --mode AUTO \
  --idempotency-key "unique-key-1" \
  --roster @roster.json

research-swarm get RUN_ID
research-swarm list
research-swarm search "query"
research-swarm artifacts RUN_ID
research-swarm verify RUN_ID
```

POSIX local source: `--local-source "/path/to/audit.canvas"`.

`start --preset` is the one-call path. Without a preset, `start` requires `--roster`: the exact resolved `roster.v2` JSON (object, `@path`, or `-` for stdin; sealed `roster.v1` documents still start). Grok is research-only and cannot invent the roster. There is no `research-swarm resolve-roster` verb; produce that roster with `research-swarm mcp --advanced` ([Advanced roster authoring](#advanced-roster-authoring)) or by assembling roster JSON. Owner/admin profile verbs live under `research-swarm profiles` (`register`, `import-candidate`, `import-candidate-bundle`, `adapt`, `normalize`) and are never MCP tools. `profiles normalize` rewrites a live registry that a pre-#72 engine rehashed; see [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md#panel_invalid--profile_invalid). What each catalog step *means* is [docs/operating-model.md](docs/operating-model.md).

The request form is `"local_sources": ["C:\\path\\to\\audit.canvas"]` on Windows and `"local_sources": ["/path/to/audit.canvas"]` on POSIX; the CLI
flag `--local-source` is repeatable. Supported audit formats include `.canvas`,
`.md`, `.json`, and `.pdf` (PDF text extraction is not OCR). The worker prompt
budget is bytes of canonical text the host embeds, not the file's container
size — a PDF may be large on disk and still fit, or fail with
`LOCAL_SOURCE_NO_TEXT` when there is no extractable text. A separate 32 MiB
host read ceiling bounds how many bytes are read from disk. If request text
mentions a real local locator (drive-qualified, absolute, `file://`, or a path
with separators) without declaring it, intake fails with
`UNDECLARED_LOCAL_SOURCE` before a run or provider call exists. Bare filenames
in prose, including runtime outputs such as `report.md`, are not locators.

**BATCHES** splits a large task into **declared lots** — causal groups the
launcher understands (a session plus the subagents it spawned, a PR plus its
thread). Each worker receives only its lot; retries do not see sibling claims.
A BATCHES roster without `lots` is rejected at intake (`LOTS_REQUIRED`),
including web retrieval with no local files; each lot must declare `seed_urls`
or local documents.
The worker ceiling is the grok-4.6 input budget of **475 424 tokens** (the
`[input_too_large]` figure observed 2026-08-28/29), counting per-file wrapping
rather than content bytes alone. A lot that does not fit fails at intake
naming that lot (`LOT_EXCEEDS_WORKER_BUDGET`); the engine does not carve it
by bytes.

A lot worker is `ASSIGNED` when the lot lists `seed_urls` (fetch those URLs,
no search) and `NONE` when `seed_urls` is empty — no tools, typical of an
all-local lot. Each ASSIGNED invocation passes `--allow WebFetch(domain:<host>)`
for the lot's hosts and `--deny WebFetch(*)`. Off-lot WebFetch that still
happens is dropped from evidence, not a fatal attempt; a paginated
continuation of an assigned URL (same origin and path, same query plus
`cursor` / `page`) counts as in-lot. Unexpected retrieval tools (WebSearch,
XSearch, MCP) still fail the attempt. Synthesis is always `NONE`. SINGLE and PANEL use `NONE` the
same way when the run has local files and empty `seed_urls`. After every lot
finishes, a synthesis worker reasons over the combined ledger — unifying
agreements and naming contradictions — instead of concatenating summaries.

**PANEL** is the opposite split: every lens sees the **same** material on a
frozen topology.

Other CLI verbs: `provide-input`, `resume`, `continue`, `cancel`, `read-artifact`.

### Bulk harvest from X and YouTube

`harvest-x` and `harvest-youtube` collect raw material at volume, outside the research loop. They need the media extra (`uv sync --extra media`: yt-dlp, and faster-whisper for the opt-in local transcription).

```bash
research-swarm harvest-x --query '"claude code" hooks' --since 2026-10-01 --until 2026-10-28 --max-searches 600
research-swarm harvest-youtube --query "claude code hooks" --max-videos 20
research-swarm harvest-youtube --url https://www.youtube.com/watch?v=VIDEO_ID
```

- **X:** Grok's X search returns at most 10 posts per call, so the range is cut into one-hour windows (`--window-hours`) and each window is paged with `max_id` until two searches in a row return nothing new. Six searches go in one Grok call. Every post ID is checked against `api.fxtwitter.com` and kept only if it exists and falls inside its window, so an invented ID never enters the corpus. `--max-searches` caps the Grok searches.
- **Per post:** full text, links, quote, metrics; photos are read by Grok (verbatim text plus a short description, four per call) and the image file is deleted once read. X publishes no transcripts, so videos are not downloaded: `media.jsonl` records them as `skipped`. `--transcribe-videos` opts in to downloading and transcribing them locally with faster-whisper (`--whisper-model` picks the size); each file is deleted after transcription and clips without sound are recorded as `no_audio`. Links are followed: X links become posts, YouTube links get the platform transcript, other pages go through the host fetcher (private networks blocked) and are stored as text. `--posts-only` stops after the posts.
- **YouTube:** only the transcript YouTube already publishes, one track per video (manual, then the automatic `-orig` track whose base language matches the video's, so an auto-dubbed video never yields a dubbed track; a lone `-orig` track is taken as the original); nothing is downloaded. `videos.jsonl` records the caption key in `transcript_track`. A video without such a track is recorded as `skipped`. `--whisper` opts in to transcribing its audio locally from a temporary file.
- **Output:** `<root>/harvests/<id>/` holds `posts.jsonl`, `media.jsonl`, `links.jsonl`, `pages/`, `youtube/transcripts/` and `corpus.md`, the combined text for analysis. The default id is derived from the query and range, so repeating the same command resumes without repeating searches.

## Quickstart (MCP, 10 minutes)

One call, after the server is registered with `"args": ["mcp"]`:

```text
start_research(
  request={"question": "Which maintained open-source MCP servers expose deep research to Claude Code and Codex, and what does each retain as evidence?"},
  idempotency_key="<fresh-key>",
  preset="everyday-decision",
  owner_inputs={"budget": "no purchase", "location": "international", "constraints": "open-source MCP only", "as_of": "2026-09-22"}
)
```

`list_presets` returns a one-line `use_when` for each preset. Poll `get_research(run_id)` no faster than `poll_after_ms`. A missing required owner input parks the run in `WAITING_FOR_INPUT` before any provider call; `provide_research_input` and `resume_research` continue it. `verify_run` checks the seal. On `COMPLETED`, read `final/brief.md`. Windows: `%LOCALAPPDATA%\ResearchSwarm\runs\<run_id>\final\brief.md`. POSIX: `${XDG_DATA_HOME:-$HOME/.local/share}/research-swarm/runs/<run_id>/final/brief.md`.

Before that call:

1. Install: `uv tool install .` from this checkout. A local interpreter is `.venv\Scripts\python.exe` on Windows and `.venv/bin/python` on POSIX.
2. Register the server under the key `argus`, with command `research-swarm` and args `["mcp"]`. Tools then surface as `argus__start_research`. No `env` block is required.
3. `research-swarm doctor` must pass. It reports the default credential and the per-interpreter isolation root, or names the expected credential path when that file is absent.

`MISSING_ISOLATION_CONFIG` on that first call means the default credential is not a regular file. Run `grok login`, or set `RESEARCH_SWARM_GROK_AUTH_PATH` to a regular file, and use a new idempotency key.

## MCP

Register the client under the key `argus` so tools surface as `argus__start_research`. The package, the CLI, and the protocol server name stay `research-swarm`. After `uv sync` or `uv tool install`, paste this block into Claude Code or Codex. Walkthrough: [Quickstart (MCP, 10 minutes)](#quickstart-mcp-10-minutes).

```jsonc
{
  "mcpServers": {
    "argus": {
      "command": "research-swarm",
      "args": ["mcp"]
    }
  }
}
```

Wire that into Claude Code, Codex, or Cursor. Same tools, same archive. To override a default, set `RESEARCH_SWARM_GROK_ISOLATION_ROOT` or `RESEARCH_SWARM_GROK_AUTH_PATH` in the server `env` block. See [Setup](#setup).

MCP tools on the default server: `list_presets`, `get_preset`, `start_research`, `get_research`, `provide_research_input`, `resume_research`, `continue_research`, `verify_run`, `cancel_research`.

`list_presets` returns a one-line `use_when` for each preset. Start with `start_research(request, idempotency_key, preset=…)`. Roster authoring is [Advanced roster authoring](#advanced-roster-authoring) (`research-swarm mcp --advanced`). Operator meaning of modes, topology, and concurrency is [docs/operating-model.md](docs/operating-model.md).

## Advanced roster authoring

`research-swarm mcp --advanced` adds `capabilities`, `list_profiles`, `get_profile`, `get_profile_template`, `create_profile`, `adapt_profile`, `list_panels`, `get_panel`, `create_panel`, `adapt_panel`, `resolve_roster`, `list_runs`, `search_evidence`, `list_artifacts`, and `read_artifact`. `capabilities()` names that flag as `mcp_advanced_flag`.

Path when no preset fits: `get_profile_template` → `create_profile` → `resolve_roster` with explicit members and per-run focus → `start_research` with the exact `roster.v2` passed separately from `research-request.v1`. Imported catalogs are seed material, not this path. Details: [docs/operating-model.md](docs/operating-model.md).

## Papers

`paper-search-mcp` is installed and sealed inside the worker home (`research_swarm/grok_isolation.py`). Sci-Hub is blocked in code (`research_swarm/paper_search_mcp_server.py`): the fetcher raises. The web contract allows search, download, read, and `download_with_fallback`; it denies `download_scihub`. Unpaywall uses `research-swarm@users.noreply.github.com`. On a paper 403, the host also tries Unpaywall and Europe PMC (`research_swarm/host_fetch.py`) and stores the open-access URL as `final_url`.

## Evaluated, not installed

- **Bright Data Web Unlocker** — anti-bot, 5k/month free. Useful for 403s that are **not** papers (product portals, vendor docs). It does not replace Unpaywall/Europe PMC and adds a paid proxy outside the seal.
- **Firecrawl** — managed Markdown, 1k/month. Duplicates WebFetch and leaves the sterile worker home.
- **Scrapling** — local stealth, but you must maintain browsers. The host fetcher already does DNS/peer/redirects; another Chromium stack does not close the DOI gap.
- **browser-use / Skyvern / gpt-researcher** — wrong category (browser agents or swarms, not fetchers). They would invent topology and break the seal.

## Sizing a run

Current table regenerated 2026-09-10 from COMPLETED PANEL runs whose
catalog-recorded seal matched the copy (`scripts/data/issue138_usage_ids.json`,
58 runs, widths 4/8/16/32/64/128). Tokens are CLI `stdout.json` usage with
cache reads included — the same unit the weekly meter counts. Unsigned
receipts are refused. Partial usage is named incomplete and is not summed as
exact. The weekly pool default is 1.05 billion CLI-reported tokens, an
equivalent, not a contract. No currency.

| PANEL members | runs | tokens per run, median | max | share of one weekly pool (median) |
|---|---|---|---|---|
| 4 | 46 | 4.4 M | 10.8 M | 0.4 % |
| 8 | 3 | 11.5 M | 11.8 M | 1.1 % |
| 16 | 3 | 21.2 M | 30.0 M | 2.0 % |
| 32 | 2 | 39.7 M | 40.5 M | 3.8 % |
| 64 | 2 | 85.7 M | 89.7 M | 8.2 % |
| 128 | 2 | 165.6 M | 189.1 M | 15.8 % |

Per lens (stdout attempt/session, n=947): min ~0, median 1.0 M, p75 1.4 M,
max 3.2 M. Cache reads are **76 %** of this sealed volume. Historical
2026-09-07 archive measurement: per-lens median 0.99 M, p75 1.42 M, max
3.86 M; new (non-cached) tokens median 0.24 M; BATCHES lots 0.20 M median
per worker; cache reads **69 %**.

Same question (the design-laws audit of #49), regenerated from the original
seals with exclusive web sources from `discovered_by` on the canonical node
(`scripts.replay_sealed_run.measure_sources_and_claims`; unknown attribution
is not exclusive). Historical rows below were measured under the post-dedup
branch-id rule and are not rewritten here. Retained claims are
`synthesis.claims` on that seal, not emitted observations and not a later
derivation.

| members | tokens per run | share of a weekly pool | retained claims | exclusive web sources | claims per M tokens | new sources per M tokens |
|---|---|---|---|---|---|---|
| 16 | 21.2 M | 2.0 % | 470 | 107 | 22.2 | 5.1 |
| 32 | 40.5 M | 3.9 % | 0 | 173 | 0.0 | 4.3 |
| 64 | 89.7 M | 8.5 % | 0 | 231 | 0.0 | 2.6 |
| 128 | 189.1 M | 18.0 % | 0 | 383 | 0.0 | 2.0 |

- 16 `rs_01M1MZHEHAM0PN0MNSZJS29H5D` engine `5400e26`, emitted 471, `contract_emitted` true.
- 32 `rs_01M1N2P5JWNDJDAY7XG05ES05W` engine `5400e26`, emitted 946, synthesis retained 0.
- 64 `rs_01M1NG1T7JYXH6XVRA5HPWSH73` engine `0cdfe89`, emitted 2142, synthesis retained 0.
- 128 `rs_01M1PQ49DWKX93QMFKAW2DHCX2` engine `f2952ad`, seal `8100cedb…`, emitted 4075, synthesis retained 0, `contract_emitted` false. A later derivation against the post-#116 compiler recovered 4075 on one replay and 4070 on the PR136 subset compile; those retentions are derivation, never this original seal. #116 is in `main`. Do **not** cite 128-member runs as currently zero-retention.

Why this differs from the 2026-09-07 issue table (kept below, not edited to
match): that corpus counted 31/61/9/2/2/4 rows and used receipt
`web.exclusive` (341 at 128) plus emitted-observation counts as "retained
claims" (954/2128/4075) on runs whose synthesis kept 0. Width 8 in that
snapshot is not 61 COMPLETED PANEL rows in the catalog today. 32 and 64
token median/max match the historical table exactly. Exclusive web sources
here are post-dedup sealed nodes, not the pre-merge journal recount and not
unique propositions. Usefulness of those claims is #137, not this table.

Historical 2026-09-07 corpus (CLI stdout, cache included):

| PANEL members | runs | tokens per run, median | max | share of one weekly pool (median) |
|---|---|---|---|---|
| 4 | 31 | 2.5 M | 7.0 M | 0.2 % |
| 8 | 61 | 4.5 M | 10.3 M | 0.4 % |
| 16 | 9 | 8.6 M | 21.4 M | 0.8 % |
| 32 | 2 | 39.7 M | 40.5 M | 3.8 % |
| 64 | 2 | 85.7 M | 89.7 M | 8.2 % |
| 128 | 4 | 182.7 M | 189.1 M | 17.4 % |

Historical 2026-09-07 same-question table:

| members | tokens per run | share of a weekly pool | retained claims | exclusive web sources | claims per M tokens | new sources per M tokens |
|---|---|---|---|---|---|---|
| 16 | 20 M | 2 % | 470 | 113 | 23 | 5.7 |
| 32 | 40 M | 4 % | 954 | 177 | 24 | 4.4 |
| 64 | 86 M | 8 % | 2 128 | 232 | 25 | 2.7 |
| 128 | 183 M | 17 % | 4 075 (0 retained, #116) | 341 | 22 | 1.9 |

1. Documented default width is 16 (~20 M, ~2 %). Intake does **not** inject 16 members; an explicit roster wins.
2. When the topic is not exhausted, run a depth round (`continue_research`) before doubling width.
3. 32 members when broad coverage is wanted from the start (~4 %).
4. 64 members only when the question demands maximal coverage, and only once #116 and #117 are in `main` (#116 is; #117 is not).
5. 128 members is not a default. It requires explicit `usage_budget.max_total_tokens` of at least 200 M or intake fails with `USAGE_BUDGET_EXCEEDED`.
6. The default ceiling of 50 M tokens corresponds to rule 3 (up to 32 members with retries). `research-swarm estimate --request FILE --roster FILE` prints the width this rule recommends for the requested budget.

Regenerate from sealed runs (no provider call):

```bash
# Windows
python scripts/usage_table_from_sealed_runs.py --manifest scripts/data/issue138_usage_ids.json --runs-dir %LOCALAPPDATA%/ResearchSwarm/runs --historical
# POSIX
python scripts/usage_table_from_sealed_runs.py --manifest scripts/data/issue138_usage_ids.json --runs-dir "${XDG_DATA_HOME:-$HOME/.local/share}/research-swarm/runs" --historical
```

Each `--run` needs `--recorded-seal` (catalog `seal_sha256`, else
`result.seal.seal_sha256`). The script binds that digest and hashes only the
files it reads; it does not walk the whole archive.

`research-request.v1` remains accepted input. Intake seals `research-request.v1.1` because `usage_budget` is always materialized. The shared-research-contract stays `v1.2.0`.

There is no hard token cap inside the current Grok CLI. Runtime cutoff stops **further** attempts and waves after each retrieved attempt; in-flight calls may overshoot.

## Tests

```bash
uv run pytest -q
```

## Troubleshooting

Agents consuming Argus from another project must report failures or unexpected
behavior, including anomalies in COMPLETED runs, as an issue in this repository
using the [issue templates](.github/ISSUE_TEMPLATE/). Attach `final/issue-packet.md`
when present. Do not edit Argus code, configuration or sealed run artifacts to
work around the problem. You may correct your own client; describe those changes
and any uncertainty about the cause. Publish only authorized, redacted details;
report security vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

Preset output is a deterministic English evidence ledger and brief.
`request.deliverable` states the research goal; it does not promise a report in
the requested language or a custom comparison structure. COMPLETED describes
runtime completion, so read the output limitations and evidence before deciding
whether your goal was met. No extra translation or prose generation is implied.

Before the first start, [docs/operating-model.md](docs/operating-model.md)
answers what to choose and in what order. After a failed or blocked run, every
error code the engine emits is documented with cause and fix in
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — including which failures
are recoverable by reprocessing a run without paying for a new one.

## License

MIT. See `LICENSE`.

Specialist method bundles under `catalogs/agency-agents-candidates-v1/` are MIT derivatives of [agency-agents](https://github.com/msitarzewski/agency-agents). Aggregated notice: [catalogs/agency-agents-candidates-v1/README.md](catalogs/agency-agents-candidates-v1/README.md).

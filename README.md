# Argus Research Swarm

[![CI](https://github.com/akivavh/argus-research-swarm/actions/workflows/ci.yml/badge.svg)](https://github.com/akivavh/argus-research-swarm/actions/workflows/ci.yml)

![Argus Panoptes — watcher of sources](assets/poster.png)

Argus Panoptes — watcher of sources. Verify the decided. Discover the unseen.

`research-swarm` is a local, durable, source-first research runtime. Any MCP or CLI client — Claude Code, Codex, Cursor, or the command line — drives the same controller, catalog, and archive. Plugins and skills are adapters, not the product.

One swarm, four modes, source-first:

| Mode | Role |
| --- | --- |
| **SINGLE** | One lens, one report |
| **BATCHES** | One task, split into declared lots in parallel; a synthesis step reasons over all lots |
| **PANEL** | Same material, different lenses on a frozen topology |
| **AUTO** | Discovery: the run grows itself (Python API opt-in; MCP/CLI pin a roster) |

Which of those to pick, in what order, and what the choice means — including
that MCP/CLI starts pin a roster **topology**, that AUTO-as-growth is
not on those surfaces, and that `chosen_max_concurrency` does not cap a
CLIENT_SELECTED wave — is [docs/operating-model.md](docs/operating-model.md).
The wave itself is [Concurrency](docs/operating-model.md#concurrency).
Do not reconstruct it from `controller.py`.

Social posts and community content can open a lead. They are never enough authority for a claim about the world. If a reference cannot be followed, the run keeps the gap, the cause, and the next possible step. It does not invent a close.

## What the runtime does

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

## Requirements

Python 3.11–3.14, [`uv`](https://docs.astral.sh/uv/), and an authenticated Grok CLI. The runtime asks for `grok-4.6`; the locally observed backend is recorded separately and is not a silent fallback.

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

```bash
uv sync --extra test
```

Or install the CLI as a tool:

```bash
uv tool install .
```

The archive lives at `%LOCALAPPDATA%\ResearchSwarm` on Windows, or `$XDG_DATA_HOME/research-swarm` / `~/.local/share/research-swarm` elsewhere. Override with `RESEARCH_SWARM_ROOT`.

## Setup

Live Grok workers need two environment variables. MCP clients such as Codex
register the server as `command` + `args` only; they do not inherit a custom
`env` block unless you add one. Export these in the process that launches
`research-swarm mcp` (or in the shell before `research-swarm start`):

| Variable | What it is |
| --- | --- |
| `RESEARCH_SWARM_GROK_ISOLATION_ROOT` | A writable directory the engine seals as the worker home. It is not your interactive Grok config. |
| `RESEARCH_SWARM_GROK_AUTH_PATH` | A **reference** to the Grok credential file. Authentication bytes are never copied or serialized; Grok's credential manager consumes the path. |

Without both, intake rejects the request with `MISSING_ISOLATION_CONFIG` before a run exists. `research-swarm doctor` checks the binary, the auth reference, and that the isolation root is writable.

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

`start` requires `--roster`: the exact resolved `roster.v2` JSON (object, `@path`, or `-` for stdin; sealed `roster.v1` documents still start). Grok is research-only and cannot invent the roster. Default catalog flow: `get_profile_template` → `create_profile` → `resolve_roster` with explicit members and per-run focus → `start` with that roster. Imported catalogs are seed material. There is no `research-swarm resolve-roster` verb; produce the roster through MCP or by assembling roster JSON. Owner/admin profile verbs live under `research-swarm profiles` (`register`, `import-candidate`, `import-candidate-bundle`, `adapt`, `normalize`) and are never MCP tools. `profiles normalize` rewrites a live registry that a pre-#72 engine rehashed; see [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md#panel_invalid--profile_invalid). What each catalog step *means* is [docs/operating-model.md](docs/operating-model.md).

The request form is `"local_sources": ["C:\\path\\to\\audit.canvas"]`; the CLI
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
The worker ceiling is the grok-4.6 input budget of **475 424 tokens** (the
`[input_too_large]` figure observed 2026-08-28/29), counting per-file wrapping
rather than content bytes alone. A lot that does not fit fails at intake
naming that lot (`LOT_EXCEEDS_WORKER_BUDGET`); the engine does not carve it
by bytes.

A lot worker is `ASSIGNED` when the lot lists `seed_urls` (fetch those URLs,
no search) and `NONE` when `seed_urls` is empty — no tools, typical of an
all-local lot. Synthesis is always `NONE`. SINGLE and PANEL use `NONE` the
same way when the run has local files and empty `seed_urls`. After every lot
finishes, a synthesis worker reasons over the combined ledger — unifying
agreements and naming contradictions — instead of concatenating summaries.

**PANEL** is the opposite split: every lens sees the **same** material on a
frozen topology.

Other CLI verbs: `provide-input`, `resume`, `continue`, `cancel`, `read-artifact`.

## MCP

The stdio server name is `research-swarm`. After `uv sync` or `uv tool install`:

```json
{
  "mcpServers": {
    "research-swarm": {
      "command": "research-swarm",
      "args": ["mcp"]
    }
  }
}
```

Wire that into Claude Code, Codex, or Cursor. Same tools, same archive.

MCP tools: `capabilities`, `list_profiles`, `get_profile`, `get_profile_template`, `create_profile`, `adapt_profile`, `list_panels`, `get_panel`, `create_panel`, `adapt_panel`, `resolve_roster`, `start_research`, `get_research`, `provide_research_input`, `resume_research`, `continue_research`, `cancel_research`, `list_runs`, `search_evidence`, `list_artifacts`, `read_artifact`, `verify_run`.

Default catalog flow: `get_profile_template` → `create_profile` → `resolve_roster` with explicit members and per-run focus → `start_research` with the exact `roster.v2` passed separately from `research-request.v1`. Imported catalogs are seed material, not the short path. Operator meaning of that flow — mode vs topology, concurrency — is [docs/operating-model.md](docs/operating-model.md).

## Papers

`paper-search-mcp` is installed and sealed inside the worker home (`research_swarm/grok_isolation.py`). Sci-Hub is blocked in code (`research_swarm/paper_search_mcp_server.py`): the fetcher raises. The web contract allows search, download, read, and `download_with_fallback`; it denies `download_scihub`. Unpaywall uses `research-swarm@users.noreply.github.com`. On a paper 403, the host also tries Unpaywall and Europe PMC (`research_swarm/host_fetch.py`) and stores the open-access URL as `final_url`.

## Evaluated, not installed

- **Bright Data Web Unlocker** — anti-bot, 5k/month free. Useful for 403s that are **not** papers (product portals, vendor docs). It does not replace Unpaywall/Europe PMC and adds a paid proxy outside the seal.
- **Firecrawl** — managed Markdown, 1k/month. Duplicates WebFetch and leaves the sterile worker home.
- **Scrapling** — local stealth, but you must maintain browsers. The host fetcher already does DNS/peer/redirects; another Chromium stack does not close the DOI gap.
- **browser-use / Skyvern / gpt-researcher** — wrong category (browser agents or swarms, not fetchers). They would invent topology and break the seal.

## Sizing a run

Measured 2026-09-07 from sealed archive CLI-reported usage (cache reads
included). This is historical. #116 is in `main`; do **not** cite 128-member
runs as currently zero-retention. The 128 replay that recovered 4075 claims
is one derivation; another replay of the same archive recovered 4070. Exclusive
web sources in this table are post-dedup sealed nodes, not the pre-merge
journal recount and not unique propositions.

| PANEL members | tokens per run (median) | share of one weekly pool |
|---|---|---|
| 4 | 2.5 M | 0.2 % |
| 8 | 4.5 M | 0.4 % |
| 16 | 8.6 M | 0.8 % |
| 32 | 39.7 M | 3.8 % |
| 64 | 85.7 M | 8.2 % |
| 128 | 182.7 M | 17.4 % |

1. Documented default width is 16 (~20 M, ~2 %). Intake does **not** inject 16 members; an explicit roster wins.
2. When the topic is not exhausted, run a depth round (`continue_research`) before doubling width.
3. 32 members when broad coverage is wanted from the start (~4 %).
4. 64 members only when the question demands maximal coverage, and only once #116 and #117 are in `main` (#116 is; #117 is not).
5. 128 members is not a default. It requires explicit `usage_budget.max_total_tokens` of at least 200 M or intake fails with `USAGE_BUDGET_EXCEEDED`.
6. The default ceiling of 50 M tokens corresponds to rule 3 (up to 32 members with retries). `research-swarm estimate --request FILE --roster FILE` prints the width this rule recommends for the requested budget.

Regenerate the table from sealed runs with `python scripts/usage_table_from_sealed_runs.py --run DIR`.

`research-request.v1` remains accepted input. Intake seals `research-request.v1.1` because `usage_budget` is always materialized. The shared-research-contract stays `v1.2.0`.

There is no hard token cap inside the current Grok CLI. Runtime cutoff stops **further** attempts and waves after each retrieved attempt; in-flight calls may overshoot.

## Tests

```bash
uv run pytest -q
```

## Troubleshooting

Before the first start, [docs/operating-model.md](docs/operating-model.md)
answers what to choose and in what order. After a failed or blocked run, every
error code the engine emits is documented with cause and fix in
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — including which failures
are recoverable by reprocessing a run without paying for a new one.

## License

MIT. See `LICENSE`.

Specialist method bundles under `catalogs/agency-agents-candidates-v1/` are MIT derivatives of [agency-agents](https://github.com/msitarzewski/agency-agents); see that catalog's `LICENSE` and `NOTICE`.

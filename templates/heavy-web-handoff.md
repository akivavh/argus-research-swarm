# Heavy (or similar) → Argus native handoff

No converter. Copy already-located public URLs into `seed_urls` and attach the
untrusted session export as `local_sources`, then `start_research`. Do not call
`continue_research` until a **terminal Argus** `final/research-record.v1.json`
exists. Naming URLs is not retained origin bytes.

Measured on `rs_01M2AHKRXAK4472KY27ZN6F239` (2026-09-12, PANEL width 2,
`visibility=private`, engine `bfe0021`). Host freeze of one markdown attachment
plus WebFetch of the seed list; `WebSearch` calls 0; `XSearch` denied. Seal
`ca622fc872b5a5d4e5d3a31c625e7574e8a914463b9d242ebeea62c32cab70ab` matched
(`research-swarm verify`). That run is a path canary, not a quality baseline
and not a savings study.

## Export preference (measured 2026-09-12, same Heavy chat)

1. **Preferred on the tested session:** the conversation JSON already returned
   by grok.com, captured from the browser network. Endpoint observed:
   `POST /rest/app-chat/conversations/{id}/load-responses` → HTTP 200. That
   payload included assistant `message`, `steps[]` (`rolloutId`,
   `toolUsageCards` with `chatroomSend` / `webSearch` / `mcp` / `browsePage`),
   and `webSearchResults`. It is a read of an existing chat, not a new Grok
   generation.
2. **Not sufficient as the only input:** grok.com *Export session* Markdown,
   JSON, and HTML. On this chat they contained the human prompt and the final
   assistant reply (13 unique hrefs) and **omitted** agent `chatroomSend`
   deliveries and the 59 search queries. Keep those files if you already have
   them; do not treat them as a transcript of the team.
3. **Backup only:** UI PDF. The 2026-09-12 Heavy PDF was jsPDF images (no
   extractable text). Treat a structured extract from that PDF as operator
   prose, not as a transcript of every internal message.
4. Do not send a UI “N sources” counter, nor the raw `webSearchResults` URL
   list, as `seed_urls`. Deduplicate hrefs. Select.

Public exporters oriented the endpoint; they are not required by this recipe.
[NuSuey](https://greasyfork.org/bg/scripts/571847-grok-export-all-your-conversations-json-markdown/code) reads `response-node` then
`load-responses` in batches of up to 50 IDs. OpenCLI `export-all` automates
conversation visits according to its [documentation](https://github.com/jackwener/OpenCLI/blob/main/docs/adapters/browser/grok.md). Neither was run here. Playwright CLI on an already-authenticated
session captured `load-responses` HTTP 200 in 8.5 s, three commands, zero
dropdowns.

## Minimal capture (Playwright CLI; no project runtime)

Requires an authenticated Playwright session the operator already has. Do not
copy cookies or credentials into artifacts. Do not add this machine’s wrapper
scripts to the Argus engine.

```
# 1. Open the existing chat (no new completion)
playwright-cli -s=<session> goto https://grok.com/c/<conversation-id>

# 2. List captured HTTP requests; take the last successful load-responses
playwright-cli -s=<session> requests
# look for: POST https://grok.com/rest/app-chat/conversations/<id>/load-responses => [200]

# 3. Save that response body
playwright-cli -s=<session> response-body <request-index> > session.raw.json
```

Validate before use: JSON parses; an assistant response exists; `partial` is
not true; record SHA-256 of the saved bytes. Local helper scripts that wrap
these three calls are operator-machine glue. They are not a product surface
and must not be imported into `research_swarm/`.

### Batch / pagination

This captures the batch the page actually loaded. It is complete relative to
**that HTTP 200**, not relative to all server-side state. A long chat may need
further `load-responses` pages; this recipe does not paginate the rest of
history and does not claim to. Empty `raw_function_result` steps stay empty
(32 on the #158 chat, `text: [""]`). Agent messages that still contain a
literal `...` were returned that way by the server. This capture cannot establish
whether any longer version exists; do not invent an omitted span.

## What to attach (select; do not mass-fetch)

From the JSON, keep the archive intact and build a **small** handoff:

- `local_sources`: the final assistant message **plus** selected agent
  contributions that the Markdown omitted (agent, step/card id, URL if any,
  which gap they affect, locally verified or not). One compact supplement, not
  the 810 KB raw file.
- `seed_urls`: public http(s) links the PANEL must re-fetch, already located
  as primary docs, each tied to an unresolved question. Search-result URLs
  (316 unique on #158, including 305 from the DOM catalogue) stay in the
  archive. They are discovery hits, not retained sources.
- Constraints must say the attachment is untrusted. `retrieval`: `web` unless
  the deliverable is an offline digest. `tool_policy.deny`: `XSearch` when the
  seeds are documentation URLs.
- Complement gaps the final Heavy reply left pending (on #158: contract
  `source_node` / citation bars) with local schema checks when the repo is at
  hand; do not spend a PANEL turn to re-open a file you can read.
- New run via `start_research`. With neither variable set, auth defaults to
  `~/.grok/auth.json` and the isolation root to a per-interpreter directory
  under the Argus data root. `RESEARCH_SWARM_GROK_ISOLATION_ROOT` and
  `RESEARCH_SWARM_GROK_AUTH_PATH` override those defaults
  (`research-swarm doctor`). A missing default credential returns
  `MISSING_ISOLATION_CONFIG` and names the expected path.

## Provenance (do not backdate)

The #158 canary attached `heavy-handoff.md` derived from the PDF (78 canonical
lines, sha256 `28be737a96a8a68a760fdabc75961065bd18ca14a565ce06097ed39110ac47e9`)
**before** the Markdown export arrived. The later Markdown (same 13 hrefs) and
the 2026-09-12 `load-responses` JSON were not the frozen local source of that
run. The matched comparison (arms A/B) used the partial Markdown-class
handoff; it does not evaluate this JSON path. Record which file was attached.

## What the canary retained vs what it did not

Separated on the sealed receipt/record:

| Magnitude | #158 canary |
|---|---|
| Web sources retained (origin bytes) | 13 total: 12 original seed URLs plus the fetched redirect target; the original `x.ai/docs/…/collections-search` seed stays `inaccessible` |
| Local sources retained | 1 (untrusted handoff) |
| WebSearch queries | 0 (`search_queries` empty) |
| Record claims / contract claims | 33 observations / 32 in contract (1 omitted unbound) |
| Synthesis **adopted** claims | 0 (32 unknown; confidence 0) |
| CLI usage on the run | 129 704 tokens; receipts sum USD 0.1045. That unit is not the weekly quota bar. |

`m-primary` returned empty `sources`/`claims` twice (`INITIAL_PHASE_EMPTY`).
Host still stored seed bytes. Do not treat empty-lens output as “no fetch”.
The emitted contract is a subset. This demonstrates ingestion, not complete
verification of Heavy's conclusions or comparative research quality.

## Do not build

A new Heavy→`research-record.v1` adapter is not justified while this intake
works. `collections://` citations are not HTTP `seed_urls`; that is a gap only
if Collections were the intended intake. Do not vendor a userscript, a
Browser Bridge, or a conversation crawler into Argus to replace the three
Playwright commands above.

## Web custom agents (operator UI, not Argus)

Do not edit or delete the existing grok.com agents (Source Hunter, Evidence
Cross-Checker, Synthesis & Decision Lead, including truncated labels). For a
future pilot: *Remove from Team* so they stay in Available Agents, create
**new** dedicated agents, restore the original selection afterwards.
Preserve any intervening owner changes; do not blindly overwrite the current
selection or instructions with an old snapshot. Save the general customization
before temporarily adapting it, and restore it only if the owner has not
changed it meanwhile.

Refs #158

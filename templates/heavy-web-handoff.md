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

## Export preference

1. **Preferred:** grok.com *Export session → Export as Markdown*. Keep the
   original file (it may embed HTML). Normalize offline if needed; do not
   discard the original. Use the normalized `.md` as `local_sources`.
2. **Backup:** UI PDF. The 2026-09-12 Heavy PDF was jsPDF images (no extractable
   text). Treat a structured extract from that PDF as operator prose, not as a
   transcript of every internal message.
3. Do not send a UI “N sources” counter as `seed_urls`. Deduplicate hrefs.

## Request shape

- `seed_urls`: the unique http(s) links already located (fetch, not search).
- `local_sources`: the untrusted export. Host freezes bytes; workers never see
  paths. Constraints must say the attachment is not authority.
- `retrieval`: `web` unless the deliverable is an offline digest.
- `tool_policy.deny`: `XSearch` when the seeds are documentation URLs.
- New run via `start_research`. MCP hosts that register only `command`+`args`
  need `RESEARCH_SWARM_GROK_ISOLATION_ROOT` and `RESEARCH_SWARM_GROK_AUTH_PATH`
  in that process (`research-swarm doctor`); otherwise intake returns
  `MISSING_ISOLATION_CONFIG`.

## Provenance (do not backdate)

The #158 canary attached `heavy-handoff.md` derived from the PDF (78 canonical
lines, sha256 `28be737a96a8a68a760fdabc75961065bd18ca14a565ce06097ed39110ac47e9`)
**before** the Markdown export arrived. A later session Markdown with the same
13 hrefs is a better future input; it was not the frozen local source of that
run. Record which file was attached.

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
if Collections were the intended intake.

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

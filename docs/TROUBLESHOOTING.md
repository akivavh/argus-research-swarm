# Troubleshooting

Every error code the engine can emit at run close, with its cause and fix.
All of these were observed, diagnosed and fixed on real runs — none are
hypothetical.

**Golden rule:** a `FAILED` or `BLOCKED` run is usually **not lost work**. The
evidence ledger (sources, claims, receipts) is written incrementally and
survives the failed close. Reprocessing re-merges the ledger and emits the
frozen contract and the report **without paying for a new run** — see
[Reprocessing](#reprocessing-a-failed-run) below.

## Where to look

| Artifact | What it tells you |
|---|---|
| `final/run-receipt.v1.json` | `contract_emitted`, terminal state |
| `final/controller-result.v1.json` | `state`, `error`, `failed_branches[].code`, sources, claims (several MB — extract fields with `python -c`, never open whole) |
| `provider/attempt-*/stdout.json` | per-worker raw output; `num_turns` tells you whether the worker actually researched |
| `runtime/checkpoint.v1.json` | live state while the run is executing |

## Error codes

### `LIVE_CAMPAIGN_TOKEN_REQUIRED`

**Hardened / shared-server mode only.** By default, an authenticated local Grok
CLI login is authorization for live attempts — no separate token ceremony.

Set `RESEARCH_SWARM_REQUIRE_LIVE_TOKEN=1` (or `true` / `yes` / `on`) when the
process serves shared or remote clients and the operator's Grok credentials must
not be spendable by every caller. Then live attempts require
`RESEARCH_SWARM_LIVE_ATTEMPT_TOKEN` from the owner path:

`research-swarm live-campaign prepare` → `preflight` → `authorize-stage` (or
`authorize`), then export the issued token path.

If you see this error without intending hardened mode, unset
`RESEARCH_SWARM_REQUIRE_LIVE_TOKEN`. If you are a non-owner client on a shared
deployment, ask the owner to authorize the campaign — failing closed there is
by design.

### `INITIAL_PHASE_EMPTY`

A worker returned a *plan* instead of research: `stop_reason` like
`in_progress`/`tooling`, zero sources, `num_turns = 1`. The runtime marks that
attempt failed and retries it — it never counts as a completed sibling.
If you see many of these, check the worker output contract: terminal
`stop_reason` values are a closed enum; "I'm starting" is not a finished title.

### `TRACE_TOOL_RECEIPT_ORPHAN`

The provider emitted an internal action (`open_page`, `find_in_page` — both are
internal steps of WebSearch) whose identity was not in the allowed tool list,
so the attempt was sealed as a trace failure even though the research happened.
Both variants are recognized as legitimate WebSearch results in current
versions. On old runs: reprocess. A genuinely unknown tool identity still
fails — that part is deliberate.

### `SOURCE_PARENT_MISSING`

A source or claim references a parent `source_id` that is not registered in the
run. Three observed causes:

1. The request's packet instructed workers to cite *nominal* source ids that
   were never registered as sources (labels are not sources — bind claims to
   the URLs actually retrieved).
2. A worker cited a source another lens of the *same run* had retrieved —
   legitimate, and current versions resolve same-run sibling sources.
3. A malformed `source_id` (e.g. an empty prefix producing `SRC--<hash>`).

The offending branch fails alone; siblings are preserved.

### `CLAIM_ID_COLLISION`

Two claims ended up with the same id (historically: a rooted branch inheriting
the identity of the claim it was spawned to investigate). Ids are namespaced
deterministically in current versions — colliding claims are renamed with an
audit trail, never silently dropped. On old runs: reprocess.

### `AMBIGUOUS_ROOT_CLAIM_ADJUDICATION`

A rooted branch adjudicated more than one root-level claim (novel claims must
name a parent). Current versions isolate the offending branch and preserve the
siblings; older versions failed the whole run closed. On old runs: reprocess.

## Reprocessing a failed run

```
python scripts/reprocess_reference_run.py --run <path-to-run-dir>
```

Re-merges the intact ledger under the current engine rules, emits the frozen
`SharedResearchContract` and regenerates `report.md`. Costs nothing: no
provider calls are made. If a branch still fails its validation, it is
excluded from the representable subset and named in the receipt — honest
absence over invented certainty.

## Quick worker health check

```
python - <<'PY'
import re, glob
for f in sorted(glob.glob('provider/attempt-*/stdout.json')):
    raw = open(f, encoding='utf-8', errors='replace').read()
    m = re.search(r'"num_turns"\s*:\s*(\d+)', raw)
    print(f, 'num_turns=', m.group(1) if m else '?', 'bytes=', len(raw))
PY
```

Real research shows `num_turns` 4-11 and stdout >100 KB. `num_turns = 1` with
~1-2 KB is a worker that answered without investigating — the bimodal cut is
clean in practice.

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
| `final/issue-packet.md` | failed branch codes, repro command, TROUBLESHOOTING anchors (when `failed_branches` is non-empty) |
| `final/controller-result.v1.json` | `state`, `error`, `failed_branches[].code`, sources, claims (several MB — extract fields with `python -c`, never open whole) |
| `provider/attempt-*/stdout.json` | per-worker raw output; `num_turns` tells you whether the worker actually researched |
| `runtime/checkpoint.v1.json` | live state while the run is executing |

## Error codes

### `UNDECLARED_LOCAL_SOURCE`

Intake found a real local locator in the request text — drive-qualified,
absolute, `file://`, or a supported audit path containing separators — that was
not declared in `local_sources`. A bare filename in prose is not a locator;
runtime outputs such as `report.md` are therefore safe to request by name. The
run is not created and no provider call is made.

Use the exact correction printed in the error, for example:

```json
{
  "question": "Audit C:\\work\\decision.canvas",
  "deliverable": "A source-bound audit",
  "local_sources": ["C:\\work\\decision.canvas"]
}
```

Workers do not read your disk. This is deliberate. To audit local files, use
`local_sources`. The host freezes the bytes, hash, date, and extracted text;
workers receive the content, never the path. Do not weaken the worker sandbox.

### `LOCAL_SOURCE_UNREADABLE`, `LOCAL_SOURCE_CHANGED`, or `LOCAL_SOURCE_INACCESSIBLE`

The host could not freeze a declared file before run creation. Fix permissions
or the path for `LOCAL_SOURCE_UNREADABLE`; stop the writer and retry for
`LOCAL_SOURCE_CHANGED`; provide a text-bearing file (or OCR a scanned PDF first)
for `LOCAL_SOURCE_INACCESSIBLE`. These failures occur before provider work.

### Declared audit source inaccessible

If a declared audit target (including a seed URL) reaches terminal state as
`inaccessible`, `final/report.md` opens with `DECLARED AUDIT SOURCE
INACCESSIBLE`. `final/run-receipt.v1.json` records
`inaccessible_audit_source_count`, IDs, and the exact gaps. This is a material
scope failure even when sibling evidence completes normally.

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

### `BLOCKED_PROVIDER_ISOLATION`

Fail-closed when the sealed Grok home is not sterile (active skills, wrong
binary/auth, discovery drift). That part is **correct by design**.

**False positive observed on concurrent PANEL waves:** several branches share
one `GrokCLIProvider`, one sterile `GROK_HOME`, and historically one
`GROK_LEADER_SOCKET`. Serializing `grok inspect` alone is insufficient because
the lock is released before paid inference. A later branch can then inspect
through the still-live leader of a sibling and observe that leader's transient
skill state without both `disabled` and `compatibilityStatus == "disabled"`.
The gate correctly treats that observation as “a non-sterile skill remains
active”, but it belongs to another physical invocation rather than the sealed
configuration being checked. No finite retry count closes the window while
the sibling inference remains active.

**Fix (current engine):** the sterile home/config remains shared and sealed,
while every physical invocation receives a deterministic private leader
socket. Its isolation re-check, inference, reconciliation, and trace export
use that same endpoint. PANEL inference remains concurrent without sharing
live discovery/session state, and a genuinely active skill still fails closed
on the first check.

If you still see this with a clean home and no concurrency: inspect skills
under the isolation root and disable anything active, then resume or reprocess.

### `CLAIM_PARENT_MISSING`

A claim names a `parent_claim_id` that is not in the run ledger. The offending
branch fails alone; siblings are preserved. Usual causes: worker invented a
parent id, or a rooted follow-up cited a claim from another branch that never
merged. Fix the packet / parent wiring; on old runs, reprocess to keep the
intact siblings.

## Legitimate non-FAILED terminals

These are **not** engine crashes. The run seals `COMPLETED` (or
`WAITING_FOR_INPUT` while paused). Clients must read the notice fields, not
only `state`.

### `WAITING_FOR_INPUT`

The run paused for owner/client input. Not a failure. Resume with
`provide_research_input` / `resume_research` when the questionnaire is answered.

### `FOLLOWUP_REQUIRED` stop reason (`COMPLETED`)

Stop reason text like *“Novel actionable gaps remain and are preserved as
FOLLOWUP_REQUIRED.”* means follow-ups were recorded on the ledger and the run
finished honestly. **Follow-ups do not suppress the frozen contract.** If
`contract_emitted` is still `false`, look for a separate cause (below).

### `contract_emitted=false` with `COMPLETED` (especially `CLIENT_SELECTED`)

When compilation cannot bind every evidence packet to a source
(`UNBOUND_CLAIM_NOT_REPRESENTABLE` / related warnings), CLIENT_SELECTED runs
stay `COMPLETED`, keep the ledger, and skip the frozen contract stamp rather
than failing the whole panel. That is **despite** follow-ups, not because of
them. Reprocess may emit a representable subset if current rules can bind the
packets; otherwise the warning remains and `final/report.md` states that no
contract was emitted.

## Failed-branch surface

Any terminal run with non-empty `failed_branches` also writes
`final/issue-packet.md` (codes, branches, reprocess command, TROUBLESHOOTING
anchors). `get_research` / MCP responses expose top-level
`failed_branch_count`, `failed_branch_codes`, and `failed_branch_notice`.
`report.md` opens with the same notice line. No invented severity — only what
happened, with pointers to this file.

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

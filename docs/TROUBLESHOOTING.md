# Troubleshooting

Every error code the engine can emit at run close, with its cause and fix.
All of these were observed, diagnosed and fixed on real runs — none are
hypothetical.

Before the first start — which mode, which catalog call, how to author a
lens for this request — see [operating-model.md](operating-model.md).

**Golden rule:** a `FAILED` or `BLOCKED` run is usually **not lost work**. The
evidence ledger (sources, claims, receipts) is written incrementally and
survives the failed close. Reprocessing re-merges the ledger and emits the
frozen contract and the report **without paying for a new run** — see
[Reprocessing](#reprocessing-a-failed-run) below.

## Where to look

| Artifact | What it tells you |
|---|---|
| `final/research-record.v1.json` | Canonical machine-first product: claims, sources, epistemic status, limitations, follow-ups. Downstream runs ingest this; `get_research` returns it as `research_record`. |
| `final/brief.md` | COMPLETED preset runs only: derivation of the sealed contract (decision, sourced table, cheaper option, checks before deciding, dated sources, not-verified). Not a second source of truth. |
| `final/report.md` | Human projection of the same record. Do not parse it as input to the next run. |
| `final/run-receipt.v1.json` | `verification` (`mode: off` or the adversarial block with `pre_verification` on the receipt, sampled coverage, and survival among judged claims — unsampled is not refuted), `contract_emitted`, terminal state, `engine` (tree hash, package version, source, and git fields at start), `roster_delivery` (`declared` / `merged` / `lost_members` from MERGED branches vs the sealed roster, never from completed attempts; `lost_members: []` on a full panel), `initial_phase_empty_by_profile_id` (counts of `INITIAL_PHASE_EMPTY` that occurred, no zeros), `empty_resume_attempts_by_profile_id` (same plus `WORKER_OUTPUT_MISSING`; sealed cap of 5 empty-lens attempts per profile, issues #165 and #211), `attempts_by_stop_reason` (grok CLI `stopReason` counts from every `provider/attempt-*/stdout*.json` envelope, failed and retried included; falls back to `provider_receipts` only when those files are absent), `coverage_manifest` (including `merged_rows`: extra coverage rows collapsed at seal), `sources_by_origin` (retained/single_origin/leads/verified_via/supporting_claims/contradicting_claims by host class `x`/`web`/`local`), plus `claims_basis` — `published_contract` when the claim counters were recomputed on the emitted subset, `ledger` otherwise — and `XSearch`/`WebSearch`/`WebFetch` call counts), `tool_policy` (declared allow/deny plus `applied_native_tools` from the dispatched contracts, omitted when the request had no policy), `branch_budget` (`max_per_lens` / `max_total` / `max_waves`, `0/0/0` when the request omitted it; a cap of `0` is zero and `null` is the declared absence of a cap), `proposals` (`emitted` / `executed` / `skipped_by_reason` from worker `branch_proposals` and `branch_proposal_*` events), `capability_usage` (derived authorised-vs-used block: native tools, paper-search, proposals, depth, owner questions, mode, source kinds, `search_result_urls_seen`, `roster_delivery`; native `calls` reuse `sources_by_origin.tool_calls`), `context_budget` (attached-material token estimate `canonical_bytes/3`, share of the per-lens budget, sealed `warn_threshold` from the request, lens input-token min/median/max from envelopes, retained claims), `contract_fallback_error` (full compile and subset compile errors when both stamps fail), `omitted_claims` / `omitted_packets` / `rebound_packets` (representable-subset pruning: claim ids, `{evidence_id, claim_id, source_id, reason}` rows — `unbound`, `unknown_source`, `citation_artifact_mismatch`, `orphan_followup` — and packets re-bound onto a drift version whose artifact sha matches the citation), `prior_record` (continuations only: `parent_run_id`, `parent_claims`, `projected_claims`, `omitted_claims`, `projection_tokens` — see [prior_record](#prior_record-continuation-ingest); a root run has no such key). A missing `engine` key means the receipt predates this field: the code that ran is not recoverable from the artifact. |
| `final/issue-packet.md` | failed branch codes, repro command, TROUBLESHOOTING anchors (when `failed_branches` is non-empty) |
| `final/controller-result.v1.json` | `state`, `error`, `failed_branches[].code`, sources, claims (several MB — extract fields with `python -c`, never open whole) |
| `provider/attempt-*/stdout.json` | per-worker raw output; `num_turns` tells you whether the worker actually researched |
| `runtime/checkpoint.v1.json` | live state while the run is executing |
| `runtime/engine-identity.v1.json` | Snapshot of tree hash, package version, `source`, and git fields taken at run **creation**. The receipt copies this; a later checkout does not rewrite it. |
| `runtime/engine-identity-mismatch.v1.json` | Written when the supervisor's identity differs from the creation snapshot. A run that never left `QUEUED` stays `QUEUED`. A run already in flight is sealed and moves to `BLOCKED`. No provider call is made. |

## Engine identity

`final/run-receipt.v1.json` → `engine` names the code that produced the run.
Two runs with the same material and model can still differ by engine. Two
wheels of the same version are distinguished by `distribution_tree_sha256`.

| Field | What it is |
|---|---|
| `distribution_tree_sha256` | Hash of the installed runtime tree (`verification.runtime_fingerprint`). Always present. |
| `package_version` | `research_swarm.__version__`. Always present. |
| `source` | `checkout` when this tree *is* the git toplevel; `installed` otherwise (wheel, `uv tool install`, or a copy sitting inside another repo). |
| `commit` | `git rev-parse HEAD` at run start. Filled only when `source` is `checkout`. |
| `branch` | `git rev-parse --abbrev-ref HEAD` at the same moment. Filled only when `source` is `checkout`. |
| `dirty` | `true` when `git status --porcelain --untracked-files=all` is non-empty. Filled only when `source` is `checkout`. |

`catalog.py` writes `runtime/engine-identity.v1.json` when the run is created
(CLI and MCP both go through `create_run`). The supervisor recaptures its own
identity at start and compares the receipt fields; a mismatch fails with
`ENGINE_IDENTITY_MISMATCH` before any provider call. A run that is still
`QUEUED` stays `QUEUED`. A run that had already left `QUEUED` is sealed and
moves to `BLOCKED` (see [Upgrading Argus with runs in flight](#upgrading-argus-with-runs-in-flight)).
A missing stamp (runs
created before #39/#80) is not a mismatch: the supervisor adopts its live
identity, writes the file, records `engine_identity_adopted`, and continues.
The receipt copies the creation snapshot at seal (`receipt_engine` in
`engine_identity.py`). Capture is at creation on purpose: a checkout under a
live run must not change what the receipt says ran.

`source: "installed"` with null git fields is **not** the same as "git was
unavailable":

- The install is not an engine checkout (`uv tool install .`, a wheel, or a
  copy nested inside someone else's `.git`). `git -C` would otherwise walk up
  and seal a foreign commit. The tree hash still names the code that ran.
- Git itself failed (`git` missing, timeout, or non-zero). Same null git
  fields; distinguish by running `git --version` on the host.

A receipt without an `engine` key predates this field (see #39, PR #42): the
code that ran is not recoverable from the artifact. A receipt whose `engine`
has only `commit` / `branch` / `dirty` predates the tree hash (see #55).

```text
python -c "import json; r=json.load(open('final/run-receipt.v1.json', encoding='utf-8')); print(r.get('engine'))"
```

## Error codes

### `ENGINE_IDENTITY_MISMATCH`

The supervisor that picked up the run is not the engine that created it. The
creation snapshot (`runtime/engine-identity.v1.json`) and the supervisor's
live identity differ on a receipt field (`distribution_tree_sha256`,
`package_version`, `source`, `commit`, `branch`, or `dirty`). A run that is
still `QUEUED` stays `QUEUED`. A run already in flight (`RUNNING`,
`WAITING_FOR_INPUT`, or `PAUSED`) is sealed and moves to `BLOCKED`. The
mismatch is in `runtime/engine-identity-mismatch.v1.json`, the event journal,
and `get_research` → `result.error`. The message names the sealed engine
identity, the current engine identity, and the remedy: reinstall the sealed
version to resume, or continue the run on the new engine. No provider call
is made.

Typical cause on Windows: `_launch_detached` used to create the supervisor
through `Win32_Process.Create` without `CurrentDirectory`. WMI does not
inherit the caller's cwd, so `python -m research_swarm` resolved through the
editable install (the principal checkout) instead of the worktree that created
the run. `Start-Process` from a grok session is the other failure: the child
dies with that session's Job Object when the turn ends, leaving `QUEUED` with
`lease_owner: null`.

The launcher now passes `CurrentDirectory` as the caller's cwd and still uses
`Win32_Process.Create` so the supervisor is outside the Job Object. Launch
from the worktree whose code should run; an editable `.pth` pointing at
another checkout is not enough. Recreate a `QUEUED` run from that tree — do not
resume the mismatched one. An in-flight run follows the upgrade steps below.

### Upgrading Argus with runs in flight

Switching a worktree branch, installing another commit, or upgrading the
package while a run is `RUNNING` is an engine change. The next `get` asks
recovery to start. Recovery compares the creation snapshot with the process
that is starting. When they differ, that `get` seals the archive and leaves
the run `BLOCKED` with `ENGINE_IDENTITY_MISMATCH`. `verify <run_id>` then
reports a matched seal. Evidence written before the refusal stays in the
archive. `resume` does not restart a `BLOCKED` run.

The error message names both identities (`source`, `package_version`,
`commit`, `branch`, `dirty`, `distribution_tree_sha256`) and the remedy:
reinstall the sealed version to resume, or continue the run on the new engine.

1. Read the sealed identity on `result.error.expected` (the same fields are
   in the message and in `runtime/engine-identity.v1.json`).
2. To go on with the engine that created the run, check out or reinstall that
   sealed commit, then `continue` the blocked run from that tree. The
   continuation stamps the sealed engine. The blocked run itself stays
   `BLOCKED`.
3. To go on with the engine you have now, `continue` the blocked run from
   this checkout. The continuation stamps the new identity.

A run that never left `QUEUED` is not sealed by this path. It stays `QUEUED`
with the same code, and `get` does not launch another supervisor while the
mismatch remains. Recreate it from the checkout that should run.

`runtime/supervisor.log` records the supervisor that handled the refusal: a
`supervisor start` line and a `supervisor exit code=ENGINE_IDENTITY_MISMATCH`
line. A supervisor that finishes any other way also writes a start line and
an exit line with a code. An empty log is a supervisor that died before it
could write those lines. Recovery of an in-flight mismatch writes them before
the seal, so `verify` covers the log.

### Windows Defender / antivirus blocks a raw source

A retained page under `sources/raw/` can become unreadable after it was
fetched. Microsoft Defender does this to shop pages that carry obfuscated
third-party JavaScript: `path.read_bytes()` raises `OSError` errno 22
(`Invalid argument`) and, before this behaviour, `_inventory` aborted the
seal (`PROVIDER_ARCHIVE_INDEX_FAILED` on the controller result). Do not
disable Defender, do not add an exclusion, and do not rename the file to
slip past the scanner.

The host records each unreadable raw file as `access_state:
quarantined_by_host` with its path, errno, and reason. The file stays on
disk and is left out of `seal-manifest.v1.json` `files`; the manifest lists
it under `excluded` with that reason. `final/run-receipt.v1.json` repeats
the row in `host_quarantined_sources`, including `source_id` when the
retained artifact names one. `verify` still reports `MATCHED` while the
file remains unreadable, and also after the host later allows the read:
the sealed exclusion is not an unsealed file. Those bytes were not hashed.
A claim supported only by quarantined sources is
not adopted: its evidence disposition leaves `adopt`, and the decision
brief lists it under **Cuarentena del host** (English: **Host quarantine**).
A claim that still has another retrieved source stays adopted.

The frozen shared-research contract has no `quarantined_by_host` value.
When a contract is emitted, that source is projected as an inaccessible
lead so the enum and the material-source rule still hold. The receipt and
`final/research-record.v1.json` keep `quarantined_by_host`.

### Unstamped legacy runs (no `engine-identity.v1.json`)

Runs created before #39/#80 have no `runtime/engine-identity.v1.json`. A
missing stamp is **not** `ENGINE_IDENTITY_MISMATCH` (that code is only for a
stamp that is present and different). The supervisor writes the live identity
as the stamp, records `engine_identity_adopted` in the event journal, and
continues. A previous supervisor that wrote `engine-identity-mismatch.v1.json`
against `expected: null` does not block recovery.

`research-swarm cancel <run_id>` sets `cancel_requested`. A live supervisor
notices within about one second and terminates only that run's in-flight
worker process tree (the worker PID and its descendants, never by executable
name). The termination call is bounded by 30 seconds. A responsive tree
stops in a few seconds, and the run reaches `CANCELLED` without waiting for
an attempt to finish. Each cut attempt is stored `CANCELLED` with the usage
flushed before the cut. Work that has not started does not start.

`get` exposes `cancel_requested: true` while the state may still be
`RUNNING`. If the supervisor is gone and the lease is missing or expired,
the next `get` or `list` seals `CANCELLED` and does not start workers. A
cancel already set when supervision starts is still honoured before the
identity comparison and without constructing the provider:

```text
research-swarm cancel <run_id> --idempotency-key <key>
research-swarm get <run_id>
```

`profiles normalize` counts as active only runs whose `lease_expires_at` is
in the future. `QUEUED`/`RUNNING` with a null or expired lease are ignored
orphans: they do not raise `REGISTRY_ACTIVE_RUNS`, and `--dry-run` (and a
real normalize) lists each as `ignored orphan: <run_id>=<state> lease_expires_at=...`.

### `SEAL_DIGEST_MISMATCH`

`verify_run` recomputed the seal manifest and its digest differs from the
digest the catalog recorded when the run was sealed. The archive may be
internally consistent — the manifest lists what is on disk and hashes itself —
and still be a rewrite: `seal-manifest.v1.json` lives inside the run directory,
so whoever can edit a retained file can also re-derive the manifest. The
catalog row is the only copy the archive cannot rewrite.

`verify_run` reports the comparison in `seal_digest_state`:

| value | meaning |
| --- | --- |
| `MATCHED` | Recomputed manifest digest equals the digest recorded at sealing. |
| `MISMATCH` | They differ. `valid` is `false` and `errors` carries `SEAL_DIGEST_MISMATCH` with both digests. |
| `UNRECORDED_LEGACY` | No digest in the catalog column and none in `result.seal.seal_sha256`. |

`UNRECORDED_LEGACY` is unverifiable, not tampered. Native runs sealed before
the catalog kept a column already stored the digest on
`result_json.seal.seal_sha256` (237 of 237 COMPLETED native rows on a
2026-09-07 copy of the production catalog; that copy was not re-measured
here). `verify_run` falls back to that value when the column is empty; a
non-empty column always wins. A rebuilt index
(`Catalog.rebuild_from_archives`) still has nothing to compare against because
it can only read the archive it is meant to check. A digest in the column is
written once at sealing and a re-seal never overwrites it.

Terminal `get_research` and `continue_research` ingest read
`final/research-record.v1.json` through `read_path_against_recorded_seal`: the
manifest is bound to the catalog-recorded digest (PR130), the path must be in
that inventory, and the hash is of the bytes actually returned. Replay input
(`runtime/checkpoint.v1.json`, `request.v1.json`) uses the same helper with
the caller-supplied catalog digest; it never trusts a copy's recomputed
manifest. Matching
`artifacts.sha256` in SQLite is not enough — that column is mutable.
`search_evidence` is an index. A hit with `index_only=true` is SQLite
`text`/`source_uri`/`payload`, not sealed bytes. A hit with
`index_only=false` took those three fields from the durable evidence file
after the anchored read; rank stays an index score. Runs with no catalog
digest (`UNRECORDED_LEGACY`) never claim sealed bytes (`index_only=true`;
`parent_seal.seal_digest_state` and `get_research`'s `record_seal` are
`UNRECORDED_LEGACY`, never `MATCHED`). A terminal run whose seal inventory
does not list `final/research-record.v1.json` is served without
`research_record`. An inventoried record that is missing or drifted raises
`ARCHIVE_ERROR`.

What the seal still does **not** cover: `catalog.sqlite` itself is outside the
manifest, so an editor who changes **both** the archive **and** the recorded
catalog digest is not caught here. That residual is the same as PR130.

```text
research-swarm verify <run_id>
```

### `MISSING_ISOLATION_CONFIG`

Intake refused to create a run because `RESEARCH_SWARM_GROK_AUTH_PATH` is
unset and the default credential is not a regular file. The error names that
path. Windows: `%USERPROFILE%\.grok\auth.json`. POSIX: `$HOME/.grok/auth.json`.
No run is created and no provider call is made. Credential bytes are never read.

When `RESEARCH_SWARM_GROK_ISOLATION_ROOT` is unset, the engine uses
`<data-root>/isolation/default-<token>`. The token hashes the resolved
interpreter and the resolved checkout (`repo_root`, sealed as `PYTHONPATH`).
Two interpreters do not share one sealed home, and neither do two checkouts
that share one interpreter. A home already sealed as
`default-<interpreter-hash>` keeps serving the checkout recorded in its
`config.toml`. The engine does not rewrite that file. Set either variable to
override its default.
`research-swarm doctor` reports which values are defaults and which are
explicit, and names the expected credential path when that file is missing.

### `PANEL_INVALID` / `PROFILE_INVALID`

`get_panel` / `get_profile` found a file for that id, but it does not validate
(stale `content_sha256`, broken JSON, missing fields). This is not
`PANEL_NOT_FOUND` / `PROFILE_NOT_FOUND`: the record exists and is unusable.
`list_panels` / `list_profiles` keep serving the rest of the catalog and put
the broken entry in `dropped: [{id, reason}]`. A whole external catalog that
fails to load appears in `dropped` with its path. `list_runs` /
`search_evidence` put an unreadable `RESEARCH_SWARM_EXTERNAL_ROOTS` path in
`warnings: [{root, reason}]` instead of returning a silent partial list.

`PROFILE_INVALID` on a live registry file whose stored `content_sha256` does
not match the current canonical recomputation (historical `qualification_state`
still on disk, hash from a pre-#72 engine) names `research-swarm profiles
normalize`. `get_profile`, `resolve_roster`, and supervisor start fail with
that code **before** a provider call. Do not wait for
`attempt profile_ref does not match its archived snapshot` after workers run.

Two engine generations must not share `%LOCALAPPDATA%\ResearchSwarm` (Windows)
or `$XDG_DATA_HOME/research-swarm` / `~/.local/share/research-swarm` (POSIX). A
pre-#72 engine rewrites files it reads: it puts `qualification_state` back and
re-hashes, so pins taken under the current engine drift. After the old engine
stops, run `research-swarm profiles normalize` (owner CLI, never MCP) on that
archive root. It rewrites every registry file to the current form, prints
`profile_id@version: old -> new` or `sin cambios`, is idempotent, accepts
`--dry-run`, copies rewritten files to
`profile-registry/normalize-backup/<timestamp>/`, and refuses with
`REGISTRY_ACTIVE_RUNS` while any run has a live lease (`lease_expires_at` in
the future). `QUEUED`/`RUNNING` with a null or expired lease are ignored
orphans and listed on stdout; they do not block normalize. Sealed roster
pins are not rewritten; a pin of the old hash against a normalized file is
still `ROSTER_PROFILE_HASH_MISMATCH`.

### `MODE_TOPOLOGY_MISMATCH`

`start_research` (or `continue_research`) received a roster and an explicit
request `mode` other than `AUTO` that does not match `roster.topology`. The
run is not created. `AUTO` is the unspecified default and is not a mismatch:
it seals `mode_resolution` instead. `BATCH` is an alias of `BATCHES`. With a
roster, topology governs — set `mode` to the same value or leave it `AUTO`.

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

POSIX: `"local_sources": ["/work/decision.canvas"]` and the same path in `question`.

Workers do not read your disk. This is deliberate. To audit local files, use
`local_sources`. The host freezes the bytes, hash, date, and extracted text;
workers receive the content, never the path. Do not weaken the worker sandbox.

### `LOCAL_SOURCE_UNREADABLE`, `LOCAL_SOURCE_CHANGED`, or `LOCAL_SOURCE_INACCESSIBLE`

The host could not freeze a declared file before run creation. Fix permissions
or the path for `LOCAL_SOURCE_UNREADABLE`; stop the writer and retry for
`LOCAL_SOURCE_CHANGED`; replace a corrupt or unparseable file for
`LOCAL_SOURCE_INACCESSIBLE`. These failures occur before provider work.

### `LOCAL_SOURCE_TOO_LARGE`

Intake refused to freeze a declared file because the **canonical text** that
would be embedded in the worker prompt exceeds `MAX_LOCAL_SOURCE_BYTES` /
`MAX_LOCAL_SOURCE_TOTAL_BYTES`, or because the file exceeds the separate
**host read ceiling** (`MAX_LOCAL_SOURCE_HOST_READ_BYTES`, 32 MiB). For
`.md` / `.json` / `.canvas`, file bytes and text bytes are the same, so the
worker-budget check still runs on `st_size` before the file is opened. For
`.pdf`, container bytes (fonts, images, object streams) are not the budget:
the host reads up to the 32 MiB ceiling, extracts text, then applies the
worker budget to that text. The error names the measured bytes, the limit,
and the excess. No run is created and no provider call is made.

A PDF larger than 32 MiB is rejected on the host ceiling without opening the
file. Shrink it, or extract the text to a `.md` first. A PDF whose extracted
text exceeds the worker budget is over the grok-4.6 input cap even if the
file looks small; split the source or use BATCHES lots.

### `LOCAL_SOURCE_NO_TEXT`

Intake extracted no retainable text from a declared PDF (image-only pages,
empty pages, or a scan with no text layer). PDF text extraction is not OCR.
The run is not created and no provider call is made. Provide a text-bearing
PDF, or OCR the scan to a text format and declare that file instead.

### `LOT_EXCEEDS_WORKER_BUDGET`

Intake refused to create a BATCHES run because a named lot would exceed the
grok-4.6 worker prompt budget. The error names `lot_id`, source count,
content bytes, estimated prompt bytes, the 1_188_560-byte / 475424-token
limit, and the content cap. No run is created and no provider call is made.

The ceiling is `GROK_46_INPUT_BUDGET_TOKENS` (475424), not the published
500_000-token context window. Bytes/token is 2.5 from the 2026-08-28/29
`[input_too_large]` rejections. The estimate adds 2_000 bytes per file plus
a 64 KiB scaffold reserve — wrapping, not content, is why 438 files / 702 KiB
failed while one file / 702 KiB passed (`estimated_local_source_prompt_bytes`
in `local_sources.py`).

Shrink the lot or add members. The engine does not split a causal group.

### `OWNER_INPUT`

A team-preset start is missing one or more `owner_inputs` marked `required`,
and `--per-case` / `per_case` was not set. The run is created in
`WAITING_FOR_INPUT` with one `pending_input_requests` row per missing key
**before any provider call**. No tokens are spent.

Relay the `prompt` on each row to the owner, answer with
`provide_research_input` (the response lands in `owner_context` as
`owner_stated`), then `resume_research`. To skip the pause, pass the answers
on start (`--owner-input key=value` / MCP `owner_inputs`) or use `--per-case`
so each missing fact becomes a constraint to answer per case and list as a
gap.

### `ROSTER_FOCUS_REQUIRED`

`resolve_roster(panel_id=…)` was called without a per-run `focus` for every
member. The message names the member and the field (`focus`). No roster is
sealed and no run is created. Mission and `starter_queries` may be omitted
(panel/profile defaults apply); `focus` may not.

Pass `member_focus` with `{member_id, focus}` for each wanted member, or use
the explicit-`members` path which already requires `focus`. Factory text is
not filled in silently.

### `ROSTER_PROFILE_HASH_MISMATCH`

`resolve_roster` (explicit `members`) or `start_research` refused a pin
whose `profile_content_sha256` is a valid sha256 hex but does not match the
catalog snapshot for that `profile_id`@`version`. The message names the
member, the hash that was sent, and the catalog hash. No run is created.

This used to surface only later, in the supervisor, after a `run_id` already
existed. The supervisor still emits the same code if a pin drifts between
start and bootstrap.

Take `content_sha256` from `get_profile`; do not invent it. If you adapted the
profile, pin the new version's hash.

### `ROSTER_PROFILE_LOOKUP_FAILED`

`resolve_roster` (explicit `members`) or `start_research` could not load the
pinned `profile_id`@`version` from the catalog. The message names the member
and the hash that was sent. No run is created. The supervisor still emits the
same code if lookup fails at bootstrap.

Call `list_profiles` / `get_profile` and pin an identity that exists.

### `ROSTER_PROFILE_STATE_MISMATCH` (historical)

Removed with the certification ladder (issue #56 part B). New `roster.v2`
documents do not carry `qualification_state`, and the supervisor does not
compare state. Sealed `roster.v1` members may still have the field; readers
tolerate it. If an old log shows this code, it was a v1 pin whose asserted
state did not match the catalog snapshot at the time.

### Campaign `PROFILE` codes (historical)

The live-campaign `PROFILE` stage is gone. Codes such as
`CAMPAIGN_PROFILE_INPUT_INVALID`, `PROFILE_QUALIFICATION_FAILED`,
`PROFILE_CAMPAIGN_CANDIDATE_MISMATCH`, and `PROFILE_OFFLINE_JUDGES_NOT_CONFIGURED`
were emitted only by that stage. Remaining stages are `C0`, `C1`, `CAPACITY`,
`C2`, and `C3`.

### Declared audit source inaccessible

If a declared audit target (including a seed URL) reaches terminal state as
`inaccessible`, `final/report.md` opens with `DECLARED AUDIT SOURCE
INACCESSIBLE`. `final/run-receipt.v1.json` records
`inaccessible_audit_source_count`, IDs, and the exact gaps. This is a material
scope failure even when sibling evidence completes normally.

### Roster partially delivered

When fewer roster members merge than the sealed roster declared, the run
still terminates `COMPLETED` (there is no `COMPLETED_WITH_ISSUES` state).
`final/run-receipt.v1.json` → `roster_delivery` is the first-class block:
`declared`, `merged`, and `lost_members` (`profile_id`, `branch_id`, `role`,
`focus`, `code`, `attempts`). Counts come from branch status `MERGED` versus
the sealed roster, not from completed attempts. `capability_usage` repeats
the same block. MCP `get_research` returns `roster_delivery` and, when
anyone is missing, `roster_partial_notice` — do not parse `failed_branches`
for this. A full panel has `lost_members: []` and no banner.

`final/report.md` and `final/brief.md` open with
`ROSTER PARTIALLY DELIVERED: N of M members merged; missing: <role> (<code>
after <n> attempts)`, next to `DECLARED AUDIT SOURCE INACCESSIBLE`. The
banner names the missing member's role (roster `member_id`), not only the
profile id.

Without a team preset the run seals as this partial panel. With a
`team-preset.v1` whose members are non-substitutable, exhausting the empty-lens
cap parks `WAITING_FOR_INPUT` instead; see [`PARTIAL_ROSTER`](#partial_roster).

```
python -c "import json; r=json.load(open('final/run-receipt.v1.json', encoding='utf-8')); print(r.get('roster_delivery'))"
```

### `PARTIAL_ROSTER`

Kind on `pending_input_requests` when a team-preset run loses a
non-substitutable member after the empty-lens retry cap. The run is
`WAITING_FOR_INPUT`. Options: `accept_partial` (seal the panel with
`roster_delivery` and the banner above) or `retry_member` (relaunch only
that lens). Answer with `provide_research_input`, then `resume_research`.
Same pause mechanism as `OWNER_INPUT`. Runs without a preset do not emit
this kind; they continue and label the result partial.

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

A worker returned a *plan* instead of research. The runtime marks that
attempt failed and retries it — it never counts as a completed sibling.

The retry budget is shared with the other codes in `CONTRACT_RETRY_CODES`,
not per code: `_contract_retry_miss_count` counts every contract miss on the
branch, including a `SOURCE_PARENT_MISSING` retrieval recorded `COMPLETED`
with `staged: false`. The sealed empty-lens cap is 5 attempts. The second attempt of a zero-tool
plan resumes the same session. Its user message is only a host `WebSearch`
of the member's starter query. That line does not come from the profile
method. If that resume is still empty, later attempts open a new session
and the user message is only that same call, so a profile that says to
ignore later messages in the session cannot veto the tool. Canary
`rs_01M4XV0XW2XDXPA375HT1CQWPT` (`canary-184-plan-only@0.1.0`) resumed four
times with that call and still returned the plan, because the first turn
had told the session to ignore later search instructions.

A preset does not skip that strategy change. On `rs_01M4XTG602FZ22MFDX67KDTHVH`
(`source-first-question@1.0.1`) `branch:roster:community` stayed empty for
five attempts on one session. Attempts 2 to 5 received only the vague
"Execute now" line: the checkpoint still held `Engine seed for this retry`,
and the end_turn short prompt dropped it. The controller then parked
`PARTIAL_ROSTER` and did not reassign, because a preset used to skip the
sibling branch. The fifth attempt of a preset zero-tool streak now
reassigns onto a sibling. If that attempt is also empty, the branch still
parks `PARTIAL_ROSTER`.

Wide client-selected runs sealed before PR #255 (roster of at least 8,
created before 2026-10-14T17:40:22Z) recovered 119 empty lenses by
resumption: 96 on attempt 2, 14 on attempt 3, 5 on attempt 4, and 3 on
attempt 5. Of those, 21 recovered on attempts 3 to 5 in the same session
after two zero-tool plans. One more, `branch:roster:plan-encoding` on
`rs_01M4D4HG2H2R726ZTWJQNJ6RFW`, recovered on attempt 5 in a new session.
Reassigning after two plans would have replaced those 21 resumes, so a
non-preset zero-tool streak still does not reassign.

A tool-using empty payload, on a roster without a preset, still reassigns
the fifth attempt onto a sibling. That attempt is a new session and uses
the sibling's method. Claims from that attempt are credited to the sibling:
their `owner_branch_id` is `lost_member_reassigned_to.reassigned_to`, not
the branch that ran the attempt. `roster_delivery` does not count claim
owners. It counts sealed roster branches whose status is MERGED
(`declared` / `merged` / `lost_members`). When the reassigned attempt
delivers, the original member's branch is MERGED, so `merged` includes
that member and `lost_members` does not. The member can be merged while
the mission's claims sit on the sibling. When that reassigned attempt is also empty, its code is
`REASSIGNMENT_EMPTY` and the branch is `BLOCKED`. A still-lost
member is listed in `failed_branches`.

`stop_reason` is **not** a closed enum. The worker schema declares it as a
free string (`minLength: 1`) so a finished title can carry information an
enum would drop. The schema also has no field for "open sources were
checked and there is nothing to report". That declaration is a gap. A
finished-sounding title and a progress title are the same payload when
claims, gaps, verification results, and retrieved sources are all absent.
Classification is `initial_phase_empty_retry_step` in `controller.py`:

1. Exact literals `in_progress` and `tooling` (`INITIAL_PHASE_EMPTY_STOP_REASONS`).
2. `_stop_reason_is_unfinished`: those literals after normalization, plus
   progress titles (`Starting…`, `Reading assigned…`, `Inspecting…`) and
   tokens `offload` / `truncat`. The prefix list is not extended for new
   verbs. Issue #234's bare `searching` title is the empty-payload rule
   below, not another prefix.
3. An executed tool receipt whose payload has no claims, no gaps, no
   verification results, no branch proposals, no coverage rows, and no
   source with `access_state: retrieved`. The title does not matter
   (`Fetching …` on #240, `searching` on #234, or any other sentence).
   A gap, a claim, a proposal, a coverage row, or a retrieved source
   paired with a claim or a gap is not this miss.
4. Fallback: zero tools and `num_turns <= 1`. For `grok-cli`, zero tools
   regardless of turn count. This is what caught `init` and
   `Starting retrieval…` on `rs_01M1GHD893X0ZRY3H31TCC1VAB` — those
   strings are not in the literal set. `TOOL_CONTRACT_NONE` stays a
   finished lot when it was not handed local documents: that contract
   cannot search open sources.

If you see many of these, the worker returned a plan or a progress title
instead of using tools. `final/run-receipt.v1.json` counts them per
`profile_id` in `initial_phase_empty_by_profile_id` (only profiles that
had at least one; input for #56 and #49) and `empty_resume_attempts_by_profile_id`
(same count plus `WORKER_OUTPUT_MISSING`; the controller retries in-session
up to a sealed cap of 5 attempts, issues #165 and #211).

### `TOOL_POLICY_VIOLATION`

The request declared a per-run `tool_policy` (allow/deny on `WebSearch`,
`WebFetch`, `XSearch`) and a worker still called a denied tool. The host
does not accept that attempt: the result is not merged. The event journal
records `tool_policy_violation` and `failed_branches[].code` is
`TOOL_POLICY_VIOLATION`. Distinct from `TRACE_TOOL_POLICY_VIOLATION`, which
is the campaign/tool-contract grant (WEB / ASSIGNED / NONE), not the
request policy.

How to declare the policy, and what the receipt echoes, is in
[operating-model.md](operating-model.md#tool-policy). A run without
`tool_policy` cannot emit this code.

Typical web-only control: `"search_plan": {"default": "web_first"}` plus
`"tool_policy": {"deny": ["XSearch"]}`. Inspect
`request.v1.json` and `final/run-receipt.v1.json` → `tool_policy`.

### `SEARCH_PLAN_TOOL_POLICY_CONFLICT` / `SEARCH_PLAN_NOT_FOLLOWED`

New requests default to X-first. A WEB plan that needs denied XSearch/WebFetch
(or denied WebSearch for `parallel`) is rejected before a run dispatch. Select
`web_first` explicitly or supply a compatible policy; no permission is expanded.
Unknown member IDs produce `SEARCH_PLAN_UNKNOWN_MEMBER`.

For accepted runs, inspect `runtime/search-plan.v1.json` and receipt
`search_plan`: declared intent, per-member applicability and attempt observations.
`SEARCH_PLAN_NOT_FOLLOWED` retains useful output and uses the existing shared
bounded retry allowance. The original miss and all receipts remain visible.
`SEARCH_PLAN_ORDER_UNOBSERVABLE` means the trace lacks trustworthy first-action
or first-turn order; it does not mean success and does not start a futile retry
loop. `roster_delivery.search_plan_misses` distinguishes delivered output from
complete X-led compliance. A failed executed X call is attempted, not missing.
After a useful merge followed by exhausted empty repairs, `merged` still counts
that delivery and `complete` remains zero. The failed repair branch/attempts
remain recorded; this does not turn them into successful attempts. A fresh
WebFetch-only recovery bypasses the failed profile method while preserving the
mission and the same restricted tool grant.
Old sealed runs without this block retain their historical absence. The host
web-follow-up phase remains unavailable in this partial cut.

### `proposals`

`final/run-receipt.v1.json` → `proposals` counts lens `branch_proposals`
the controller saw and what it did with them. `emitted` is the number of
proposal rows in `attempt_outputs`. `executed` is
`branch_proposal_planned` events (sibling attempts that ran).
`skipped_by_reason` groups `branch_proposal_skipped` (`over_per_lens`,
`over_total`, `over_waves`, `duplicate_target`, `duplicate_branch`,
`duplicate_source`, `unknown_role`). `unknown_role` means the proposer
had no roster member to inherit; prose in `role` does not skip.
`branch_proposal_planned` payloads include `requested_role`,
`role_binding` (`named` / `inherited` / `unresolved_role_inherited`),
`bound_member_id`, and `bound_profile_id`. `branch_budget` on the same
receipt is the sealed request (zeros when omitted).

```text
python -c "import json; r=json.load(open('final/run-receipt.v1.json', encoding='utf-8')); print(r.get('branch_budget')); print(r.get('proposals'))"
```

A budget of `0/0/0` does not plan siblings: `executed` stays 0 and
`skipped_by_reason` is empty because those skip events are not emitted.
`emitted` can still be non-zero. Genealogy rows for executed proposals
carry `proposed_by`. Leftovers are followups with `kind: branch-proposal`
on the controller result, not frozen-contract kinds.

See [operating-model.md](operating-model.md#branch-budget).

### `sources_by_origin`

`final/run-receipt.v1.json` (and `coverage_manifest` on the same document)
carries a run-level summary derived from locators the ledger already stored.
It does not change how sources are retrieved. Contribution counters sit next
to `retained`: `leads`, `verified_via`, `supporting_claims`, and
`contradicting_claims`. They share the receipt with `capability_usage`.

```text
python -c "import json; r=json.load(open('final/run-receipt.v1.json', encoding='utf-8')); print(r.get('sources_by_origin')); print(r.get('tool_policy'))"
```

Each retained source also has `origin` (`x`, `web`, or `local`): `x.com`,
`twitter.com`, and `t.co` (including a resolved t.co URL) are `x`;
owner-provided local files are `local`; other HTTP(S) locators are `web`.
The same field appears on coverage rows and on `research-record.v1`
sources. `retained` counts retrieved sources of that class; `single_origin`
counts those whose locators are only that class. The receipt also carries
`n_web_exclusive` (HTTP URLs with exactly one discovering member) and
`shared_urls` (HTTP URLs with two or more). A URL with no `discovered_by`
is neither exclusive nor shared. `leads` counts discovery
nodes (`lead` / `signal` / `echo`) of that class plus sources of that class
that appear as `discovered_via` on another node. `verified_via` counts
retained sources of a *different* class whose `discovered_via` chain
includes this class. `supporting_claims` counts claims that have at least
one *qualifying* evidence packet of this class: retrieved, cited against a
retained artifact (`citation.artifact_sha256`), disposition not `reject`,
and `evidence_relation` `supports`. The packet's own class and every class
on its `discovered_via` chain are credited. `contradicting_claims` counts
the same way for retrieved, cited packets whose relation is `contradicts`;
a claim carried only by contradicting evidence is not supported, and a
claim with both is listed under both. `claims_basis` says which claim set
those two counters cover: `published_contract` when the run emitted a
frozen contract (the counters are recomputed on the emitted subset after
publication), `ledger` otherwise. The controller result keeps the `ledger`
basis; the receipt carries the published one. `tool_calls` lifts
`XSearch` / `WebSearch` / `WebFetch` from `tool_called` events.

`discovered_via` on a source graph node is the discovering lead (the source
whose URL or discovery parent produced this retrieval). It is not
`parent_source_id`, which remains the fetch chain.

Lineage and evidence quality are separate readings. Each claim on the
research record carries `discovery_origin` (the class it came through, `x`
before `web` before `local`) and, in the contract synthesis notes too, a
`verification_class` (what the retained evidence does for it):

- `only_x`: an x-origin packet or an x lead in the `discovered_via` chain,
  and no qualifying web packet.
- `x_verified_web`: an x-origin packet or an x lead in the chain, plus at
  least one qualifying web packet — retrieved, cited against a retained
  artifact, disposition not `reject`, relation `supports`. A web fetch that
  failed, was never cited, was rejected, or contradicts the claim leaves it
  `only_x`.
- `only_web`: at least one qualifying web packet and no x packet or x lead
  in the chain. A failed fetch, an uncited packet, a rejected packet, or a
  contradicting packet is not `only_web`.

An `only_x` claim without an explicit `followup_required` mark is marked
`followup_required` by the compiler (and recorded in warnings). A `reject`
backed by a qualifying contradicting web packet (the packet's own origin,
not a web ancestor in lineage) is left as it stands: host-validated
contradiction settled it. An isolated `adopt` or `reject` without that
evidence does not evade the only_x follow-up. Workers must cite
the web source they verified against in the same claim, or mark the claim
themselves.

The frozen SharedResearchContract schema is unchanged; origin,
`discovered_via`, and verification class are artifact / notes fields, not
contract schema fields.

### `capability_usage`

`final/run-receipt.v1.json` → `capability_usage` is derived at seal (no provider
call). Native `calls` are `sources_by_origin.tool_calls`; `tool_policy_applied`
is a boolean — the declared allow/deny stays on `tool_policy`. Aggregate with
`research-swarm campaign audit`. Receipts sealed before this field are derived
from `runtime/events.v1.jsonl` and marked `derived_from_events`. See
[operating-model.md](operating-model.md#capability-usage).

```text
python -c "import json; r=json.load(open('final/run-receipt.v1.json', encoding='utf-8')); print(r.get('capability_usage'))"
```

### `context_budget`

`final/run-receipt.v1.json` → `context_budget` is derived at seal from the
threshold sealed on `request.v1.json` (`context_budget.warn_threshold`,
default 0.25). Attached material is host-projected local sources
(`canonical_bytes/3`); seed fetches stay in tool usage. `lens_input_tokens`
is min / median / max of `usage.input_tokens` on
`provider/attempt-*/stdout*.json`. `start` prints the same share and, at or
above the sealed threshold of the 475,424-token per-lens budget, a warning to
split by `focus` or trim — it does not refuse.

Calibration observed on `rs_01M1PFXG341DB5G3S0YY7S02GZ`: median
`usage.input_tokens` was 57,779 against 171,578 canonical bytes (≈ 3 bytes
per token). That run's start warning used env
`RESEARCH_SWARM_CONTEXT_BUDGET_WARN_THRESHOLD=0.05`; the supervisor did not
inherit it, so the receipt re-derived `warn_threshold: 0.25` / `warned:
false`. The threshold now lives on the request so start and receipt match.

```text
python -c "import json; r=json.load(open('final/run-receipt.v1.json', encoding='utf-8')); print(r.get('context_budget'))"
```

### `TRACE_TOOL_RECEIPT_ORPHAN`

The provider emitted an internal action (`open_page`, `find_in_page` — both are
internal steps of WebSearch) whose identity was not in the allowed tool list,
so the attempt was sealed as a trace failure even though the research happened.
Both variants are recognized as legitimate WebSearch results in current
versions. A WebFetch (or other WEB call) that has identity but no result
record is dropped from the receipt and does not fail the attempt
(`rs_01M2Q6SA0CP2EWHZBENJF66T0M`). A native `Web search:` update whose own
status is not `completed` (observed `failed` on the update and on
`rawOutput`, beside completed siblings) is dropped the same way. A completed
update whose id does not match, or a completed `open_page` / `find_in_page`
without a URL or pattern, still fails closed. On old runs that still sealed
`TRACE_TOOL_RECEIPT_ORPHAN` for a missing result: reprocess. A genuinely
unknown tool identity still fails — that part is deliberate.

### `TRACE_ARTIFACT_RECEIPT_MISSING`

Grok 1.0.46 exports payloadless `tool_completed` telemetry with lifecycle
IDs distinct from the payload-bearing WebFetch calls. Treating those notices
as source evidence made artifact parsing reject otherwise bound responses.
The parser now ignores completion telemetry only when it contains neither
request arguments nor response payload. A WebFetch whose native `Fetch:`
update never completes (no status, no rawOutput; the chat-history request
remains) is dropped with the result-less WEB calls and does not fail the
attempt. A real WebFetch payload that is not that incomplete update, and is
not bound to a receipt, still fails closed. Keep the original sealed run untouched;
validate retained traces offline before starting a linked continuation.

### `ATTEMPT_ID_COLLISION`

Planning produced an attempt id that already exists on the run (typically a
terminal row). The controller refuses **before** invoking the provider. The
catalog immutability guard is unchanged: a terminal attempt still cannot be
rewritten. Continuation ids are run-scoped (`attempt:<run_id>:branch:…:n`) so
they cannot collide with the parent's `attempt:branch:roster:mN:1`. If this
code appears, the planner reused an id — inspect `runtime/checkpoint.v1.json`
→ `attempts` (extract fields with `python -c`) and do not retry the same
identity.

### `SUPERVISOR_FAILED`

The supervisor died after the controller returned, or a `CatalogError` leaked
out of `execute()` (historically: rewriting a `COMPLETED` retrieval as
`FAILED` when merge hit `SOURCE_PARENT_MISSING`). The sealed
`final/controller-result.v1.json` used to be an empty stub (`0` claims, `0`
sources) even when `runtime/checkpoint.v1.json` still held `staged_results`
and `attempt_outputs`.

Observed on `continue_research` of a sealed PANEL (`rs_01M1MNRVTY4P7BZ6RYCH792VHM`,
`rs_01M1MPMNZS7DDZXYRNS5A9J3F9`, continuation of `rs_01M1MMDGFS64DFNMQ0EZG014Q0`):
workers finished; `sync_execution_graph` then raised `terminal attempt
attempt:branch:roster:m1:1 is immutable` (same shape as the parent ids, but
the colliding row was **this** run's own staged `COMPLETED` retrieval, not a
copied parent row).

Current versions: continuation attempt ids cannot match the parent's; a
planned id that is already terminal fails closed as `ATTEMPT_ID_COLLISION`
before any provider call; merge no longer tries `COMPLETED` → `FAILED`; and
a supervisor exception seals the checkpoint's `staged_results` /
`attempt_outputs` instead of an empty record. To recover claims from an old
empty seal without paying for a new run:

```
python scripts/reprocess_reference_run.py --run <path-to-run-dir>
```

That path merges leftover `staged_results` in memory and does not rewrite
the original archive.

### `SOURCE_PARENT_MISSING`

A source or claim references a parent `source_id` that is not registered in the
run. Three observed causes:

1. The request's packet instructed workers to cite *nominal* source ids that
   were never registered as sources (labels are not sources — bind claims to
   the URLs actually retrieved).
2. A worker cited a source another lens of the *same run* had retrieved —
   legitimate, and current versions resolve same-run sibling sources.
3. A malformed `source_id` (e.g. an empty prefix producing `SRC--<hash>`).

The runtime retries `SOURCE_PARENT_MISSING` **once** at the worker boundary
(`CONTRACT_RETRY_CODES` in `controller.py`). Sources appended earlier in
that same rejected batch are rolled back with it. They are not part of the
run ledger, and a later lens retry does not carry their source ids. A
second miss blocks that branch alone; siblings are preserved. The budget is shared across the
contract codes: a `SOURCE_PARENT_MISSING` followed by an
`INITIAL_PHASE_EMPTY` is two misses on that branch, not one each. Retrieval
has already sealed the attempt `COMPLETED`; the retry is a new attempt id.
The catalog will not
accept `COMPLETED` → `FAILED` (that rewrite was `SUPERVISOR_FAILED` on
continue of a sealed PANEL — see above). A continuation worker that cites
`source_id`s from `prior_research_record` (the parent's namespaced ids) is
the fourth observed cause. Current versions copy those prior sources onto
the child ledger as `known_sources` before merge, so lineage
`continuation_of` → child is accepted. A `parent_source_id` that is in
neither the prior record nor this run still fails closed.

### `SOURCE_GRAPH_CYCLE`

A source node's parent chain revisits a node already on that walk — a cycle
of length 1 is a self-parent (`parent_source_id` equal to its own
`source_id`). Observed on PANEL run `rs_01M1N0PT1R55CKDKAZGHW5R8W3`: the
canonical node for a popular paper (`zhou-pmc`) had been aliased from a
numbered seed and from other members' ids; rewrite of the dangling seed
parent onto that canonical id stored a self-parent. `_validate_source_graph`
then failed **every later branch** at merge, even branches that never
touched the cyclic node. The run sealed `COMPLETED` with
`contract_emitted: false`.

This is an engine defect, not a worker contract miss. Identify the node from
`final/controller-result.v1.json` (extract fields with `python -c`, never
open the whole file):

```text
python -c "import json; d=json.load(open('final/controller-result.v1.json', encoding='utf-8')); print(d.get('error')); [print(s['source_id'], s.get('parent_source_id')) for s in d.get('sources') or [] if s.get('parent_source_id')==s.get('source_id')]"
```

Current versions never persist a self-parent: parent resolution follows
`source_aliases` to the surviving registered node even when an intermediate
id is still in the shared `source_index`, and `_merge_staged_results`
rebuilds that index from `result.sources` before each staged member. When
the resolved parent is the node itself, the canonical node is stored with
`parent_source_id: null`. A cycle still present in the subgraph a branch is
merging fails **that branch only**; the merge is rolled back so aliases and
parents from that proposal do not land on the shared graph. Later branches
that do not introduce the cycle continue and the run can still emit a
contract with their claims. The code is not retried at the worker boundary.

On old runs that sealed without a contract: reprocess.

### `COVERAGE_ITEM_DUPLICATE`

At seal, `_finalize_coverage` requires one terminal row per coverage
`item_id`. Identical extra fetches of the same `source_id` (the #15
convergence path) used to append one `duplicate` row per sibling branch
with the same `item_id` (`source:seed:N:call:<sha-or-call>`). Width 2–8
almost never collided; a 16-lens PANEL hit it twice (`rs_01M1MH0WHQAB5Z8RYN4DRF5SEW`,
`rs_01M1MHZYFSFCDSG7S1887HAA8Q`) and threw away all provider work.

Current versions merge those rows at seal: `processed` wins over
`duplicate`; among `duplicate` / `inaccessible` / `excluded` / `failed` /
`drift` the first row in send order keeps its state and the rest are
listed on `merged_from` with `branch_ids`. `coverage_manifest.merged_rows`
counts how many extra rows were collapsed. The run receipt copies that
manifest.

The code is still raised when the same `item_id` has **incompatible**
terminal states the rule does not cover: `processed` versus
`inaccessible`, `excluded`, `failed`, or `drift`. The message names the
item and the two states. That is a real ledger inconsistency, not width
cost. Inspect `runtime/checkpoint.v1.json` → `coverage` for that
`item_id` (extract fields with `python -c`, never open the whole file).
On old runs that only collided on identical `duplicate` rows: reprocess.

### `COVERAGE_STATE_NON_TERMINAL`

A coverage row reached seal with a state outside `{processed, duplicate,
inaccessible, excluded, failed, drift}`. The engine cannot claim the
visible result set is closed. The error names the `item_id`. Inspect the
checkpoint coverage row for that id; the worker or host-fetch path left a
non-terminal state. Fix the emitter; on old runs, reprocess only after
the current engine maps that state to a terminal one.

### `CLAIM_ID_COLLISION`

Two claims ended up with the same id (historically: a rooted branch inheriting
the identity of the claim it was spawned to investigate). Ids are namespaced
deterministically in current versions — colliding claims are renamed with an
audit trail, never silently dropped. On old runs: reprocess.

### `AMBIGUOUS_ROOT_CLAIM_ADJUDICATION`

A rooted branch adjudicated more than one root-level claim (novel claims must
name a parent). Current versions isolate the offending branch and preserve the
siblings; older versions failed the whole run closed. On old runs: reprocess.
Rooted workers receive the root ID and the one-root limit in their initial
and retry prompts. The merge guard remains enforced.

### `BLOCKED_PROVIDER_BINARY`

The exact Grok executable no longer matches the version/build/channel/SHA-256
pin in `research_swarm/grok_isolation.py`. This is an intentional fail-closed
control, not a reason to disable binary verification.

The supported local pin is Grok 1.0.46, build `2765805b9442`, stable, SHA-256
`e09c0893cee4850a569bd90e7aed956ea503b34f551637d58187ca4dfb931611`.
On 2026-10-01 the provider rejected the previous 1.0.5 pin with HTTP 426 and
required 1.0.13 or later. Updating Grok alone therefore cannot repair an engine
still pinned to 1.0.5.

The supported upgrade command, measured with `grok update --help` on 2026-10-01,
is `grok update --version <VERSION> --stable` (or `--alpha` for that channel).
`--check --json` reports availability without installing. That command selects
a version and a channel. It does not hash the executable, and the CLI has no
native byte pin. Argus keeps the exact version, build, channel, and SHA-256
together, and live inference keeps `--no-auto-update`, because an unpinned
updater has already replaced a binary between two attempts of one campaign.
A version range, a floating "latest", or disabling the digest check is not a
repair.

After an intentional update, validate the new exact executable through the
existing isolation preflight, check that an incorrect digest still fails,
rotate the default pin while retaining its predecessor in
`SUPERSEDED_GROK_BINARY_PINS`, and run the repository gate and a live research
validation. Never edit sealed run artifacts or replace a pin with a wildcard.
Use a distinct isolation root when the interpreter or checkout changes.
Already sealed failed runs remain historical evidence; reprocessing them
cannot retry a rejected provider request. A new run is required after repair.

### `BLOCKED_PROVIDER_ISOLATION`

Fail-closed when the sealed Grok home has active external content, the wrong
binary/auth, or discovery drift.

The sealed `config.toml` also pins the Python interpreter (`command`) and the
checkout (`PYTHONPATH`) of the paper-search stdio server. Those bytes are
write-once. Switching between the global install and `uv run`, or between
worktrees, against the same isolation home raises `BLOCKED_PROVIDER_ISOLATION`.
The message names the field that differs (`command`, `PYTHONPATH`, or any
other pinned key), the sealed value, and the expected value. Do not edit
the sealed file. Point `RESEARCH_SWARM_GROK_ISOLATION_ROOT` at a separate
directory for each interpreter and checkout. When that variable is unset, the
separate directory is already the default:
`<data-root>/isolation/default-<token>`, where `<token>` hashes the resolved
interpreter and the resolved checkout. An existing
`default-<interpreter-hash>` home still serves the checkout that sealed it,
and that file is not rewritten.



**Observed root cause of the former skill false positive:** Grok initializes a
new home by deploying its own packaged skills under
`<GROK_HOME>/bundled/skills`. `grok inspect --json` reports those rows with
`source.type == "bundled"` and may omit both `disabled: true` and
`compatibilityStatus: "disabled"` because they are part of the pinned runtime,
not user contamination. Timing during that deployment made early PANEL
branches pass and later branches fail, which was previously misdiagnosed as a
concurrent leader/socket race. Locks, retries, and private sockets did not
address the actual classification error.

**Current gate policy:** an active skill is trusted only when inspect marks it
as `source.type == "bundled"` and its source path is inside the sealed
`<GROK_HOME>/bundled/skills` tree. Bundled skills are inventoried but are not
deleted or disabled, and their deployment counters are excluded from the
post-preflight security-state comparison. The pinned binary hash authenticates
that runtime bundle. Every active user, project, external, malformed, or
out-of-tree skill still blocks with `BLOCKED_PROVIDER_ISOLATION`; disabled
external skills remain inventory and remain part of the drift comparison.

For a current failure, inspect the attempt's
`provider/<attempt>/isolation-gate-failure.json`. `details.active_rows` lists
the exact external rows rejected by the gate, and `env_probes` records the
home and invocation endpoint used for the decision.

### `MCP_READY_TIMEOUT`

The native readiness barrier reached its bounded timeout before the required
MCP servers were ready. A validated `before_prompt` report has
`promptSubmitted: false`; it does not establish that the attempt cost zero.
Inspect the retained `stdout.json`, `terminal.json`, and `preflight.json` for
the session, required servers, statuses, wait, and timeout. Do not increase the
timeout or weaken the barrier to turn the failure into a passing result.

### `MCP_READY_UNAVAILABLE`

The native barrier refused the attempt before submitting the prompt because
required MCP infrastructure was unavailable. Inspect the retained readiness
report for the failed server and the attempt's stderr or native logs for a
concrete startup error. A server status alone does not identify its cause.
Keep missing usage unknown, and do not repeat a provider call without evidence
of a relevant change.

### `MCP_READY_UNVERIFIED`

Native readiness could not be established, or its terminal report could not
be validated. Inspect the retained stdout, terminal, preflight, and session
binding rather than inferring readiness from model text. A validated error
envelope can report `before_prompt` with `promptSubmitted: false`; an absent
or invalid envelope does not prove those facts. A later read-only MCP or SDK
probe describes that probe's startup, not the cause of the original failure.

The pinned 1.0.45/c845 barrier can refuse before its overall maximum when a
separate one-second MCP-list RPC cannot be verified. A pending/unresolved
report may contain the configured fallback or a prior snapshot; it does not
distinguish an RPC timeout, transport failure or invalid response. Refusals
also attempt a bounded local trace export: inspect `reconciliation.json` and
any retained `trace.tar.gz`. These diagnostics do not turn the refusal into
success, authorize another prompt, or make missing usage zero.

### `MCP_CONNECTING_DURING_ATTEMPT`

The audit found a matching native connecting-reminder event and history row
bound to the current session, prompt identity, and turn. Retain both archive
members and their hashes when reviewing the failure. Any retry must use the
existing full-prompt retry policy; a reminder in arbitrary text is insufficient
proof and does not authorize an extra call.

### `MCP_HISTORY_UNVERIFIED`

The native archive did not prove the complete bound turn span. The
`mcp_history_audit` remains `unverified` with reason
`native_mcp_history_unverified`. New audits also expose `diagnostic` containing
an exception type and a fixed `guard_failure` name; arbitrary parser exception
text is replaced by `unclassified_parse_failure`.

For example, `current_prompt_missing_or_ambiguous` can occur when a compacted
history loses the human row's `prompt_index` or changes its exact text. A
matching prompt substring does not restore identity. Preserve the original
archive and receipt; replaying the reader can add diagnostic evidence without
executing MCP, submitting a provider prompt, or changing the original result.
Archive size, member safety, identity, and chronology checks still apply.

A rebuilt history can instead bind through the native `updates.jsonl` journal
when its original human `promptIndex`, receipt `promptId`, session, unique
operation identities, completed turn and exact compaction checkpoint agree.
Those reports identify `binding_source=native_updates` and retain journal and
checkpoint hashes. Buffered ACP records are ordered by native emission IDs,
cross-checked against native timestamps. A checkpoint's next-index counter is
never substituted for the human turn index. Complete native events and the
existing paired MCP-reminder checks remain mandatory; missing, duplicated or
contradictory proof stays unverified. Offline replay does not rewrite receipts
or qualify an earlier failed comparison.

### `BLOCKED_WEB_CAPABILITY_UNVERIFIED`

Preflight refused to start a worker because Grok's native web surface could
not be proved. The probe is `grok --no-auto-update --help` under the sealed
isolation home. The engine requires each of these literals **exactly once**
in `stdout + stderr` (after stripping ANSI CSI SGR sequences):

- `--tools <TOOLS>`
- `--disable-web-search`
- `Disable web search and web fetch tools`

The exact-once rule is not relaxed. A marker missing, duplicated, or joined
with other help text still blocks.

**Known cause:** a supervisor started from a grok session inherits that
session's colour-enabled console. `grok --help` then emits CSI sequences
*inside* option names (`\x1b[1m--disable-web-search\x1b[0m`), so the three
literals are no longer contiguous and the count fails. Reproductions from a
plain shell (no colour) pass. A retry does not help while the child still
sees a colour terminal.

**Mechanism:** every auxiliary and worker child environment the provider
builds (`_base_env` / `_provider_env_controls`, and the isolation
`child_env`) sets `NO_COLOR=1`. The CLI has no `--no-color` flag; `NO_COLOR`
is the switch it honours (confirmed: `NO_COLOR=1` on the supervisor was
enough for the PR #75 canary; `TERM=dumb` is not required). As a second
line, the probe strips CSI SGR (`\x1b[...m`) before counting so a leaked
colour terminal cannot split the literals.

The probe is retried **once after 5 seconds** when the first `--help` exits
non-zero or the marker counts fail. Only the second failure produces this
code. `--version`, `inspect`, `plugin list`, and `models` are not retried;
they still persist evidence when they fail.

**Where the evidence is:** `provider/<attempt-slug>/preflight-failure.json`
(the attempt directory, created when the probe fails — even if no worker
ran). If preflight ran before an attempt existed, the same file is in the
run's `provider/` directory. The error message names the path. The file
holds the **raw** command, exit code, stdout/stderr (truncated at 64 KiB
with a mark), marker counts taken after CSI stripping, timestamp, isolated
`GROK_HOME`, and probe attempt number. When CSI had to be removed, the
capture sets `ansi_stripped: true` and the error message says so if the
stripped text still fails. A retried `--help` stores **both** captures. A
first-fail / second-pass preflight continues; the attempt receipt then has
`capability_probe_retried: true` and the file is still retained.

This block happens before paid invocation. Reprocess will not re-run the
probe. Inspect `preflight-failure.json`, then **relaunch** a new run. If the
raw stdout contains CSI inside option names, the `NO_COLOR` control is the
fix and a new engine with it should pass; if the markers are genuinely
absent after stripping, the pinned Grok binary is the defect.

### `prior_record` (continuation ingest)

`continue_research` does not truncate the parent's `research-record.v1` at
32 KiB. The host writes a structured projection to
`runtime/prior-research-record.v1.json` inside `prior_projection_tokens`
(default 24 000): ranked claims with bounded text, disposition, verification
class, and source ids; open followups in full; sources as `{id, url, kind}`
with no payloads. Claims that do not fit the budget are counted in
`prior_projection_omitted` and copied onto the receipt as
`prior_record.omitted_claims`. `known_claim_ids` is always the complete
parent set, so a child can still cite an omitted claim by id.

The receipt block is present only on continuations:

```json
"prior_record": {
  "parent_run_id": "rs_…",
  "parent_claims": 141,
  "projected_claims": 63,
  "omitted_claims": 78,
  "projection_tokens": 23982,
  "parent_seal": {
    "seal_sha256": "<catalog digest of the parent>",
    "seal_digest_state": "MATCHED"
  }
}
```

`parent_seal.seal_sha256` is the digest the catalog held for the parent at
ingest, not the child's own seal and not the copy's self-hashed manifest.

A root run has no `prior_record` key. `prior_projection_tokens` on the
request must be a positive integer; `0` or a negative value fails intake
before a run exists. Workers are told to refer to prior claims by id.
Omitted claim *text* is a prompt gap, not a missing id in the ledger. An
older engine that capped the parent at 32 KiB ingested 0 claims from
`rs_01M1N5RHBP1TKEG8K9J6KYE1GN` (141 claims); that is the contrast.

### `CLAIM_PARENT_MISSING`

A claim names a `parent_claim_id` that is not in the run ledger after
canonicalization. Current engines **do not fail the run**: they clear that
parent link, keep the claim, record a warning, and add an `absence_ledger` /
`limitations` note. Sibling members keep their claims and the run still
emits a contract.

Two observed causes:

1. **Doubled prefix (engine defect).** Continuation workers copy a prior
   `claim_id` that already starts with `claim:` and prepend `claim:` again.
   `attempt_outputs` then carry `parent_claim_id` values like
   `claim:claim:attempt:branch:roster:m2:2:claim:d7-40-70` while the parent
   record has `claim:attempt:branch:roster:m2:2:claim:d7-40-70`. Identify it
   with `python -c` (never open the whole file):

   ```text
   python -c "import json; d=json.load(open('final/controller-result.v1.json', encoding='utf-8')); rows=[(c.get('claim_id'), c.get('parent_claim_id')) for out in (d.get('attempt_outputs') or {}).values() for c in out.get('claims') or [] if str(c.get('parent_claim_id') or '').startswith('claim:claim:')];
   [print(a, b) for a, b in rows[:12]]; print('doubled', len(rows))"
   ```

   Current engines collapse `claim:claim:X` to `claim:X` at worker ingest,
   namespacing, prior-claim registration, and merge (same helper for
   `source:` / `attempt:` / `followup:`). Replay leftover
   `attempt_outputs` through the current merge to recover the claims.

2. **Invented or truncated parent.** The cited id is still absent after
   canonicalization (worker invented it, or the prior-record ingest omitted
   that claim). The link is cleared; the claim and the rest of the panel
   stay. Older engines raised `CLAIM_PARENT_MISSING` at merge and, when
   every member hit it, sealed **0 claims** with
   `PARTIAL_MEMBER_FAILURE` (`rs_01M1N6WEJM5Q72P489DFVGNT06`,
   `rs_01M1N80NC70QQT7Q6Q8X9T2C1Y`, continuations of
   `rs_01M1N5RHBP1TKEG8K9J6KYE1GN`). Reprocess those archives; do not pay
   for a new run just to recover the leftover outputs.

### `PROMPT_EXCEEDS_PROVIDER_BUDGET`

The worker prompt exceeded the grok-4.6 input budget (475424 tokens). Two
gates, same code:

1. **Before the CLI.** If the sealed `prompt.md` is larger than
   `MAX_WORKER_PROMPT_BYTES` (475424 × 2.5 = 1_188_560 bytes), the provider
   raises without invoking grok. Details: `prompt_bytes`, `limit_bytes`,
   `limit_tokens`.
2. **After the CLI.** grok exits 1 with
   `[input_too_large] Current message (N tokens) exceeds budget (475424 tokens)`.
   The provider maps that to this code and does **not** reconcile a trace —
   the sampling call never started. This is not a backend-identity failure.

On BATCHES, intake should already have rejected an over-budget lot as
`LOT_EXCEEDS_WORKER_BUDGET`. This code still fires for a synthesis payload
or any prompt that grew past the estimate. Shrink the lot or the synthesis
payload.

A lens retry trims carried peer material (`known_sources`,
`current_dispositions`, `known_claims`, and the same kind of ledger on
`failed_lots` or `prior_research_record`) until the prompt fits.
`prompt_trim` in that prompt records each trimmed section's before and after
byte counts. The request, the branch, the method, and seeded URLs are not
trimmed. A prompt that still exceeds the budget keeps `prompt.md` and writes
`provider/<attempt>/prompt-sections.v1.json`. The error `details.sections`
maps every section to its byte size, and the message names the largest one.

An emit-from-retrieved retry (the instruction begins `Emit claims or gaps
from the URLs already retrieved`) does not trim that ledger down to the
provider budget. It drops the ledger. The ceiling is
`EMIT_FROM_RETRIEVED_PROMPT_BYTES` (64 KiB). `prompt_trim.reason` is
`emit_from_retrieved` and each dropped section has `after_count: 0`. Seeded
URLs stay. One remaining seeded URL is kept even if that single URL is past
the ceiling.

Look at `provider/attempt-*/prompt.md` size and the error `details`.

### `PROVIDER_INVOCATION_AMBIGUOUS`

The grok watchdog expired and its process tree was terminated. The provider
writes `terminal.json` with `state: watchdog_timeout` and
`reconciliation.json`. Trace export is read-only: it does not start another
inference call. `trace_exported` says whether that export succeeded.

The controller then reconciles the preassigned session. Retrieved URLs from
that trace and from earlier attempts on the same lens are kept as observed
leads before the lens can be listed in `failed_branches`. The attempt
outcome `reconciliation` records `consulted`, `reconciled`, `sources_kept`,
and `recorded_before_lost`.

When those URLs exist and the empty-lens cap still has room, the next
attempt is an emit-from-retrieved retry on that session, not a lost lens.
At the cap, the lens is marked lost only after that reconcile. The branch
`stop_reason` names the URL count. It does not ask the operator to authorize
a reconcile that already ran.

This is not `PROMPT_EXCEEDS_PROVIDER_BUDGET` (the prompt was accepted and
the process was killed) and not `BLOCKED_MODEL_OR_TRACE` (trace export
failed after a call that itself finished).

Inspect `provider/attempt-*/terminal.json`, `reconciliation.json`, the
attempt outcome `reconciliation`, and source rows with
`access_state: observed` on that branch.

### `WORKER_OUTPUT_MISSING`

The provider finished but `_parse_worker_output` found nothing ingestible.
The **message** tells the two cases apart:

| Message | What happened |
|---|---|
| `worker returned no output` | stdout was empty or whitespace |
| `worker output could not be parsed` | stdout had bytes that were not a worker JSON object |

This is not `WORKER_SCHEMA_INVALID` (one unambiguous object that failed the
schema) and not `WORKER_OUTPUT_AMBIGUOUS` (more than one distinct candidate).
Pretty-printed concatenated objects are accepted; the last valid one wins
(see #33). The same salvage runs on an envelope whose `structuredOutput`
is null when `structuredOutputError` reports a JSON parse error (for
example `trailing characters`): the objects are in `text`, and the last
schema-valid one wins. The attempt receipt records that salvage in
`output_salvage` (`source: text`, `selected: last_schema_valid`). See #248.
Inspect `provider/attempt-*/stdout.json`. `num_turns = 1` with
~1–2 KB often means the worker answered without investigating.

### `WORKER_CANCELLED`

The grok CLI envelope (`provider/attempt-*/stdout.json`) ended with
`stopReason: "cancelled"` (or `structuredOutputError` and no
`structuredOutput` after fewer turns than a normal `end_turn` /
`max_turns` finish). Observed shape on grok CLI 1.0.5 with
`--json-schema` structured output:

- `num_turns` 2–4, `structuredOutput: null`,
  `structuredOutputError: "model did not produce structured output"`,
  empty stderr;
- `text` is concatenated interim status objects (`stop_reason: "starting
  retrieval"`) — the worker was cut while still retrieving.

The engine retries **once in the same physical attempt**: fresh
`--session-id`, same sealed `prompt.md`, journal event `attempt_retried`
with the reason, first envelope kept as `stdout.retry-1.json`. Only a
second cancellation becomes `WORKER_CANCELLED` on `failed_branches`.
The message names `num_turns` and `structuredOutputError`. A normal
`end_turn` envelope without parseable output stays
`WORKER_OUTPUT_MISSING` and is not retried.

This is a grok CLI / provider-side cancellation, not an operator
`CANCELLED` run. grok 1.0.5 (`grok --help`, 2026-09-04) has
`--max-turns` for the turn budget and no flag or documented
`config.toml` setting that controls `stopReason: cancelled`. Campaign
rates come from `final/run-receipt.v1.json` → `attempts_by_stop_reason`.

Inspect `provider/attempt-*/stdout.json`, `stdout.retry-1.json`, and
`attempt-retried.json`.

### Oversized fetched pages

Symptoms on a PANEL or SINGLE whose `seed_urls` (or discovered pages) are
living standards: repeated `cancelled` / `WORKER_OUTPUT_MISSING`, interim
status objects that say the page came back "truncated", `usage.input_tokens`
already 100k+ by turn 2. Observed on WCAG 2.2 (`~512 KiB` origin HTML) and
the WHATWG HTML multipage index (`rs_01M1NCAH7WN2EMDHV21DJ8HX5J`,
`rs_01M1NAHN2BS4W3S75BNA5ZW9ZZ`). The #95 in-place retry hits the same
pages the same way and does not help.

Grok CLI delivers native `WebFetch` results straight to the model. The host
does not intercept that tool result: `host_fetch.py` is a *second* origin
retrieval for retention, after the session. grok 1.0.5 (`grok --help` and
`[toolset.web_fetch]`, 2026-09-04) has `proxy_endpoint` / `allow_local` /
`allowed_domains` and `GROK_WEB_FETCH=0|1` — no payload-cap flag. Grok
already truncates with `[web_fetch content truncated: showing first N of M
bytes.]` and saves the rest to the session folder; that remainder is still
large enough to cancel the worker.

`[toolset.web_fetch].proxy_endpoint` (and `GROK_WEB_FETCH_PROXY`) is a
classic HTTP *egress* proxy, not a fetch-service the host can rewrite.
Measured 2026-09-04 against grok 1.0.5 (`5115b46bc9`) in an isolated
`GROK_HOME` (user `~/.grok/config.toml` untouched):

```toml
[toolset.web_fetch]
proxy_endpoint = "http://127.0.0.1:52021"
allow_local = true
allowed_domains = ["example.com"]
```

`grok inspect --json` accepted the key (no `configWarnings` for
`toolset.web_fetch`). A logging listener on that port then saw, for
`WebFetch` of `https://example.com`:

```text
CONNECT example.com:443 HTTP/1.1
Host: example.com:443
```

followed by a TLS ClientHello (`16 03 01…`). There was no `GET`/`POST` of
the target URL as a parameter, and a distinctive `GATEWAY_MARKER` body
never reached the model (`HTTP request failed` after the tunnel was not
completed). HTTP target URLs are upgraded to HTTPS before fetch, so the
same CONNECT+TLS path applies. A CONNECT proxy cannot return a capped
body without MITM, which grok's rustls roots would reject. The host
therefore cannot cap the worker-facing payload today.

What the engine does:

- System prompt: after grok's own truncation marker (or the word
  `TRUNCATED`), fetch by section/anchor or `WebSearch` the clause; never a
  second full `WebFetch` of the same URL. That instruction is the only
  live mitigation.
- There is no `web_fetch_payload_cap_bytes` field and no
  `project_web_fetch_payload_for_worker` helper. A request that sets the
  field is rejected as an unsupported intake key.
- Origin bytes in `sources/raw` stay a second host GET after the session
  (`HostSourceFetcher`); they are not the bytes the worker read.
- `attempts_by_stop_reason` reads every `provider/attempt-*/stdout*.json`
  (including `stdout.retry-1.json`). A run whose attempts all failed still
  reports e.g. `{"cancelled": 2, "end_turn": 1}` instead of `{}`.

```text
python -c "import json; r=json.load(open('final/run-receipt.v1.json', encoding='utf-8')); print(r.get('attempts_by_stop_reason'))"
```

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
contract was emitted. When the subset stamp also fails, the warning names
both errors and `final/run-receipt.v1.json` carries `contract_fallback_error`.

### `broken_source_reference` under `contract_emitted=false`

The frozen contract refuses an evidence packet, citation, or parent pointer
whose `source_id` is not in `source_graph`. On CLIENT_SELECTED this used to
kill the representable-subset stamp after a few unbound packets had already
blocked the full compile: an aliased / versioned node was dropped while a
retained packet still named it. The subset now resolves `source_aliases` and
`version_of_source_id` the same way the full compile does, and keeps every
source a retained packet still references.

The representable-subset builder applies one invariant before compile:
every remaining packet binds a registered source whose retained artifact
matches `citation.artifact_sha256` (when a citation is present) and whose
`scope` / `authority` equal that source; every remaining follow-up
references a remaining claim or is a worker-gap; every remaining
source-graph node whose `kind` is material has a retained artifact in
this run; and every remaining ledger event with disposition `adopt` is
supported only by packets bound to `material` / `corroborating` sources. Anything that violates the invariant is pruned
and listed with a reason (`unbound`, `unknown_source`,
`citation_artifact_mismatch`, `orphan_followup`,
`material_source_unretained`); the disposition rule downgrades instead of
pruning and is listed under `downgraded_claims`.

A worker-minted short id (for example `source:apcacontrast.com-calc`) that is
neither a registered node (`source:attempt:…` / `source:seed:N`), an alias,
nor a `version_of` chain is `unknown_source`: the packet is omitted, the
claim is omitted if it then has no bound packet, and follow-ups of omitted
claims are `orphan_followup`. After that prune, every remaining `source_id`
is in the subset's `sources` by construction.

Seeing `broken_source_reference` inside a subset compile is a compiler bug —
reprocess a copy with `scripts/reprocess_reference_run.py` or
`scripts/replay_sealed_run.py` and file the unresolved id. A cycle in
`source_graph` (`source_graph_cycle`, including a node that parents itself)
is a separate defect (see #85 / #86), not this rewrite.

### `citation_artifact_mismatch` under `contract_emitted=false`

The frozen contract requires `citation.artifact_sha256` to equal the
referenced source's `artifact_ref.sha256`. Byte drift is the usual cause:
the controller keeps a second fetch of the same URL as
`source:…:drift:<hash>` (`Recorded byte drift for …` on the warning list)
while a packet still names the canonical node and cites the other version's
sha. The subset re-binds that packet onto the version node that carries the
cited sha (`rebound_packets` on the warning and on
`final/run-receipt.v1.json`). If no registered node has that sha, the
packet is omitted with reason `citation_artifact_mismatch`. Seeing this
code inside a subset compile after reprocess is a compiler bug.

### `evidence_scope_mismatch` under `contract_emitted=false`

The frozen contract requires `evidence_packets[].scope` (and `authority`)
to equal the referenced source. A packet can go stale when the source is
later promoted or aliased and the packet is not rewritten. The subset
copies `scope` and `authority` from the bound source before compile, so
this code must not appear on a subset stamp. Seeing it there is a
compiler bug — reprocess a copy and file the packet id.

### `material_source_unretained` under `contract_emitted=false`

The frozen contract requires `kind` `material` / `corroborating` /
`contradictory` to have `access_state: retrieved` and a retained
`artifact_ref`. A continuation copies parent sources onto the child
ledger as `declaration_kind: prior_source` with the parent's `kind` and
no child artifact, so both the full compile and the subset used to fail
`material_source_invalid` at `$.source_graph[N]` before packet prune.
The subset re-types that inherited node to `lead` (a reference, same
`source_id` and `declaration_kind`, lineage to the parent run stays). A
this-run material node with no retained artifact is omitted from the
subset with reason `material_source_unretained`, together with packets
that cite either kind of unretained node (`omitted_sources` /
`omitted_packets` on the warning and on `final/run-receipt.v1.json`).
Seeing `material_source_invalid` inside a subset compile after reprocess
is a compiler bug.

### `adopt_non_material` under `contract_emitted=false`

The frozen contract accepts only `material` / `corroborating` sources as
support for disposition `adopt`; a `lead`, `signal`, `echo` or
`contradictory` node under an adopted claim raises `adopt_non_material`
at `$.ledger_events[N].evidence_ids`. Packet binding, artifact match and
scope were checked by the subset invariant, the disposition-versus-kind
pairing was not, so a full 128-member PANEL could still lose the whole
stamp over a single claim. The schema checks every ledger event, not only
the latest one, so the subset re-marks each violating event
`followup_required` in place (a new revision carrying the same packets
would raise `revision_without_new_evidence`), re-links and rehashes the
claim's event chain from the first rewritten event on, and adds the
explicit follow-up the frozen contract requires for that disposition. The claim, its packets and its sources stay on the
subset; the change is listed as `downgraded_claims`
(`{claim_id, reason: adopt_non_material_downgraded}`) and as one warning
per claim, which the stamp carries into `synthesis.limitations`. Seeing
`adopt_non_material` inside a subset compile after reprocess is a
compiler bug.

### worker-gap follow-ups under `contract_emitted=false`

A worker may declare an actionable gap with no `claim_id` (`kind` on the
ledger / frozen follow-up is `worker-gap`; the id looks like
`followup:worker-gap:attempt:…`). Those rows are representable: `claim_id`
is `null` and the originating `attempt_id` plus `owner_lane_id` (the
branch) are required instead. They must not be dropped on the way to the
stamp, and they must not fail the schema. If `contract_emitted` is still
`false` with only worker-gap follow-ups on an otherwise clean ledger, that
is a compiler bug, not an honest gap. Claim-bound follow-ups are unchanged
(`claim_id` remains a string). That shape ships as
`shared-research-contract.v1.1.0`. A published schema file is immutable;
a change is a new versioned file. Validation selects the schema from the
document's `schema_version`, so sealed `v1.0.0` contracts still validate
against `schemas/shared-research-contract.v1.0.0.schema.json` and a
`v1.0.0` document with `claim_id: null` stays invalid. Unknown
`schema_version` values are rejected. The compiler emits `v1.2.0`, which
differs from `v1.1.0` in one field: `budget.authorized` may be `null`.

### budget.authorized

`null` on a budget block means **no authorization ceiling was declared** for
that unit. It is not "unlimited" and it is not zero: it is the absence of a
declaration. When the request has no campaign policy, the compiler emits
`authorized: null` plus a derived `audit.warnings` line saying so. When a
sealed campaign policy is present, `authorized` is
`policy.max_physical_sessions` (unit `provider_attempts`) and that warning
is omitted. Before `v1.2.0` the compiler wrote `authorized = used`, so
the frozen validator's `used <= authorized` check could never fail and a
green contract said nothing about spend. The check now runs whenever a
number is present and is skipped, not faked, when it is `null`. Sealed
`v1.0.0`/`v1.1.0` contracts keep their numeric field and their own schema
file.

### router_decision.discarded_alternatives

Unchosen frozen modes are listed with the selection evidence the run actually
has. `CLIENT_SELECTED` pins a topology: the other modes were not requested
and were not evaluated against routing invariants. AUTO/legacy routing
reports the selected topology and `route_reason`. The compiler does not
write that an unchosen mode "failed invariants" after the fact.

### audit.adapters on native publication

Native compile writes one `dynamic-controller-result.v1` → current contract
adapter record (`dynamic-compiler-v1`). It does not rebuild a P8 lane
payload or invoke `run_lane_v2_adapter`. That adapter remains the
import/export boundary for real `p8-1-lane-response.v2` documents.
`CLIENT_SELECTED` still omits empty COMPLETED attempts from the representable
subset so a sibling without sources cannot hide a contract-ready ledger;
native full compile no longer aborts on `LANE_ADAPTER_ATTEMPT_EMPTY`.

### USAGE_BUDGET_EXCEEDED / USAGE_BUDGET_EXHAUSTED

`USAGE_BUDGET_EXCEEDED` is intake/preflight: the estimate exceeds
`usage_budget.max_total_tokens` without `acknowledge_over_estimate`, or a
128-member roster lacks an explicit ceiling of at least 200 M. No run
directory is created and the provider is not called.

`USAGE_BUDGET_EXHAUSTED` is runtime: after an attempt is retrieved, remaining
queued work and new retries are not dispatched. Attempts already in flight
may finish and overshoot. This is not a Grok CLI hard cap; the CLI does not
expose one. `acknowledge_over_estimate` does not disable the runtime cutoff.
Missing live usage is not treated as zero consumed: new spend stops with
`USAGE_UNOBSERVED` and `actual` is left unset.

Campaign cell/run/session refusals: `CAMPAIGN_CELL_SLOT_USED`,
`CAMPAIGN_RUN_CAP_EXHAUSTED`, `CAMPAIGN_SESSION_CAP_EXHAUSTED`,
`CAMPAIGN_WALL_EXCEEDED`, `CAMPAIGN_POLICY_MISMATCH`,
`CAMPAIGN_TOKEN_CEILING_EXCEEDED`.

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

Re-merges the intact ledger under the current engine rules and attempts the
frozen `SharedResearchContract` **without provider calls**. Use this when the
run failed at seal (`COVERAGE_ITEM_DUPLICATE`, `SUPERVISOR_FAILED` after
workers, a now-fixed merge rule, a namespacing bug) after the workers had
already finished. The script reads `runtime/checkpoint.v1.json`, merges any
leftover `staged_results`, applies current `_finalize_coverage`, and prints
state, claims, sources, `merged_rows`, and whether a contract would emit. It
does not write back into a sealed archive — copy the run directory if you
need new `final/` bytes.

A sealed FAILED run in the live archive is left untouched on purpose: the
campaign that produced it may still be reading it. Reprocess a copy.

When the sealed checkpoint already has empty `staged_results` (merge ran;
seal failed later — `SOURCE_GRAPH_CYCLE`, contract compile),
`reprocess_reference_run.py --run` does not re-merge: there is nothing
leftover to merge. Use:

```
python scripts/replay_sealed_run.py --run <path-to-copied-run-dir>
```

That restages `attempt_outputs` onto the pre-merge ledger (seeds from
`request.v1.json`, not the sealed source set), runs `_merge_staged_results`
with a shared `source_index`, and compiles the frozen contract (full, or
the representable subset). Always work on a copy outside the catalog;
never on `%LOCALAPPDATA%/ResearchSwarm/runs` (Windows) or
`$XDG_DATA_HOME/research-swarm/runs` / `~/.local/share/research-swarm/runs` (POSIX).

If a branch still fails its validation, it is excluded from the
representable subset — honest absence over invented certainty.

Single-attempt claim-merge replay (older path) still works:

```
python scripts/reprocess_reference_run.py --run-dir <path-to-run-dir> --raw-json <worker.json> --attempt-id <id>
```

## Replay output is a derivation, not the original retention

`scripts/replay_sealed_run.py` writes `controller-result.v1.json`,
`shared-research-contract.v1.json`, `metrics.json`, `research-record.v1.json`
and `run-receipt.v1.json` into `--out` (default `<run>/replay/`). Those files
are a **derivation**: the sealed `attempt_outputs` re-merged and re-compiled
under the engine checked out now. They are not the retention the run sealed,
and they do not replace it — the script never writes back into `final/`.

**Live finalization and replay share one publication function.**
`research_swarm.publication.publish_controller_result` (`research_swarm/publication.py:147`)
is called from live `_finalize` (`research_swarm/service.py:2512`) and from
`compile_replayed` (`scripts/replay_sealed_run.py:479`). The steps are the same:

| Step | Where |
|---|---|
| Full compile | `publish_controller_result` |
| Representable subset | same, on `CLIENT_SELECTED` |
| Subset compile | same |
| Unbind citation mismatches | `unbind_citation_mismatches` / script wrapper `mark_unfrozen_packets` at `scripts/replay_sealed_run.py:385` |
| Compile a tighter subset | same function, not a script-only extra |

Adopt-on-non-material and `historical_unknown` are no longer a publication-only
repair: merge, ledger revision and the subset pruner use
`research_swarm.contracts.eligibility` so those claims never reach compile as
`adopt`. `mark_unfrozen_packets` only unbinds citation sha mismatches.

A replay claim count is still a derivation count, not the original retention.
Compare it to live only after both went through `publish_controller_result`.

`--recorded-seal-sha256` is required. It must be the catalog-recorded digest of
the original run. Do not hash the copy's `seal-manifest.v1.json` and pass that
back in. Replay binds that digest with `anchored_seal_inventory` and reads
`runtime/checkpoint.v1.json` and `request.v1.json` through
`read_inventoried_bytes` / `read_path_against_recorded_seal` (#118): membership
in the anchored inventory and the hash of the bytes actually returned. A
tampered copy that then reseals itself still fails — the expected digest is
the catalog's, not the copy's new manifest. `--out` (default `<run>/replay/`)
is rejected when it would overwrite sealed trees (`final`, `inputs`,
`runtime`, `provider`, `sources`, `artifacts`, `profiles`) or the run
directory itself.

### How to read `derived_from_seal`

Replay record and receipt carry `derived_from_seal`:

- `seal_sha256`: the caller-supplied recorded digest of the original seal
- `origin_kind`: `catalog_matched` when the digest came from the catalog column
  (or `result.seal.seal_sha256` fallback already stored at sealing)
- `engine`: `receipt_engine` of the checkout that ran the derivation

Live `final/run-receipt.v1.json` has `engine` and does **not** have
`derived_from_seal`: it is the original, not a derivation. #121.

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

# Experimental stock workflow boundary

The opt-in worker runs one stock Grok deep-research workflow inside a SINGLE
Argus attempt. Grok owns planning, child execution and scheduling. Argus owns
admission, cancellation, retained artifacts, citation capture, the pending
ledger and the terminal seal. PANEL and the ordinary session worker keep their
existing selection and execution contracts.

This implementation is an experimental boundary, not the completed three-way
comparison or a recommendation to change PANEL's default. The earlier
[proposal](README.md), [pending projection](pending-projection.md), native ACP
lifecycle controls and material-delivery controls remain distinct evidence.

## Selection and admission

```python
request["mode"] = "SINGLE"
request["native_workflow"] = {"breadth": 2, "agent_budget": 6}
request["usage_budget"] = explicit_authorized_budget
```

New opt-in requests seal `research-request.v1.4`. Requests without this option
continue to seal v1.3. The request must have an explicit token ceiling, web
retrieval, zero branch expansion and verification off. Per-tool overrides and
campaign family reservations are not qualified by this spike and are refused.
The native script honors breadth only from two through six; other values are
refused instead of silently accepting its default. Six agents cover the stock
two-question path's planner, researchers, two verifier shards and reporter;
the native agent budget bounds count, not token consumption.

The initial supported binary is the qualified operator candidate SHA256
`49daf96ec035197f7e9a44678107379509ce1e2e067b52f57e987c47b49165be`.
Its stock script must match
`241c483c83fb88004907e7afb8fcc544a791f293ff9d2cdafb917c919c09d5f5`.
A different binary needs explicit qualification before admission. The existing
operator manifest and exact-byte candidate binding are reused.

## Reused mechanisms and remaining boundary

The provider reuses `ProviderInvocation`/`ProviderReceipt`, sterile Grok
preflight, the native trace exporter, exact-session and backend validators,
bounded export-member validation, the pending-only projector, `HostSourceFetcher`,
`RetentionStore`, controller merge, ledger, receipts and `verify_run`.

The maintained [ACP Python SDK](https://github.com/agentclientprotocol/python-sdk)
0.12.1 supplies stdio framing, RPC correlation, schema models, observers and
vendor extension dispatch. It supports Argus's Python range. The existing
case-local client demonstrated native control feasibility but duplicated those
transport mechanisms; the SDK is used at the product boundary. Grok's stock
named workflow and its persisted state remain the scheduler. A model keepalive
and a modified native script are unnecessary for this route. The residual Argus
work is ownership/status binding, capture, provenance and receipt integration.

[markdown-it-py](https://github.com/executablebooks/markdown-it-py) parses
CommonMark citation destinations; Python's HTML parser handles HTML links.
Plain URI leads are also inventoried. These external links orient the
implementation; retained native controls determine the selected binary's
observed behavior, rather than a claim of universal ACP/Grok compatibility.

## Evidence contract

- A dedicated owned home/workspace seals two generated profiles. Only the
  native workflow can spawn the selected general-purpose workers. Their
  profiles expose public web tools, disable imported instructions/skills and
  MCP inheritance, and contain the invocation's delimited untrusted material.
  The native isolation variant admits no active MCP server. The ordinary CLI
  worker's MCP/readiness contract is unchanged.
- Each attempt allocates a short temporary runtime root and records its home
  and cwd in the attempt archive. Native Windows persistence nests encoded cwd
  and has temporary-file path limits. Host reads support extended Windows paths;
  this does not remove the native writer's limits. Runtime files are retained
  separately from the archive and are not automatically deleted by this spike.
- The persistent ACP session uses the preassigned parent UUID. Command/tool
  discovery and the persisted parent profile/model/sandbox are checked before
  the launch. Returning from the launch prompt does not finish the attempt.
- Matching native notifications and persisted revisions establish the workflow
  outcome. The parent's automatic completion must have its native
  `workflow-completed-…` binding, occur after the outcome and finish its turn.
  Argus does not send a model wait/keepalive prompt.
  Live status uses notifications rather than polling a state file that the
  native Windows writer removes and renames. The observed elapsed clock can
  advance within an otherwise unchanged revision; state conflicts still refuse
  completion. Terminal capture requires the matching persisted revision.
- Script, arguments, state, journal, full report and every physical session's
  native trace are captured before close can evict state. Exact Research/Verify
  system-prompt members must contain the sealed material packet. Unsafe or
  duplicate archive members, wrong ownership, a changed script or arguments,
  incomplete capture and unconfirmed shutdown refuse a successful receipt.
- SDK observer frames are retained as **decoded messages**, not represented as
  original stdout bytes. Native exported files and source bodies retain their
  original byte digests. No headless `MCP_READY` object is synthesized for ACP.
- The artifact API publishes the parent native trace, receipt and a host-created
  `native-evidence.tar.gz` containing the complete retained family proof. Its
  member inventory and bundle digest are bound in the receipt. Original native
  exports stay byte-for-byte inside that bundle; the bundle itself is explicitly
  a host archive, not a native export. Recovery refuses changed bundle bytes.
- Each HTTP citation from the report or structured research/verifier locators
  has one host-retained or inaccessible disposition, preserving occurrences,
  locator variants, final URL and cause. Host capture creates no native WebFetch
  receipt. Other locators have an explicit supplied-source or inaccessible
  disposition; report paths are never opened as files.
- Native verdicts remain untrusted provenance. Claims stay insufficient with
  null quote/locator/support fields. Capturing a page does not establish target
  applicability or independently validate a native judgment.
- Native per-agent counters are retained separately. The family total remains
  unknown while parent rollups and child counters cannot establish a complete,
  non-overlapping total. Missing usage is never zero. The ordinary dispatch
  ceiling does not establish a hard cap on in-flight native work.

Owner cancellation/watchdog uses the owned workflow's native stop command,
then bounded process cleanup. Native paused/failed/cancelled outcomes remain
explicit. This spike does not provide an in-flight owner-input channel or
transparent native recovery. A completed retained receipt can be read back
without dispatch; work without that receipt remains ambiguous, and implicit
relaunch/resume is refused. Full recovery qualification belongs to its separate
comparison and failure cases.

## Before live comparison

Freeze exact clean source, candidate, question, declared material, roster and
acceptance for all three arms. Complete both local platform suites/gates and
the adapter's native controlled canary. Reuse the already-qualified material
delivery and lifecycle controls instead of repeating them. A further live case
needs its marginal evidence benefit, expected cost/unknowns, explicit ceilings
and fresh authorized-period billing guard recorded before dispatch.

The same-day PANEL/native-alone/hybrid table must preserve partial outcomes,
inaccessible citations, pending claims and missing usage. Historical runs do
not substitute for the new common reference. Neither this implementation nor
passing local tests completes issue #173.

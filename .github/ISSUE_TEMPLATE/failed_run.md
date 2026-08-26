---
name: Failed run
about: Report a terminal run with one or more failed branches
title: "[run] <error code or short symptom>"
labels: type/bug
---

## Before filing

Check [docs/TROUBLESHOOTING.md](../../docs/TROUBLESHOOTING.md). Known errors
include their cause, fix, and whether reprocessing can recover the run without a
new provider call.

Use the matching error label when applicable:

- `BLOCKED_PROVIDER_ISOLATION` caused by concurrent isolation drift:
  `err/isolation-race` and
  [troubleshooting](../../docs/TROUBLESHOOTING.md#blocked_provider_isolation)
- `SOURCE_PARENT_MISSING`: `err/source-parent-missing` and
  [troubleshooting](../../docs/TROUBLESHOOTING.md#source_parent_missing)
- `UNDECLARED_LOCAL_SOURCE`: `err/undeclared-local-source` and
  [troubleshooting](../../docs/TROUBLESHOOTING.md#undeclared_local_source)

## Run identity

- **run_id**: `rs_...`
- **mode**: AUTO | SINGLE | BATCHES | PANEL
- **Argus version/commit**: (`git rev-parse --short HEAD`)
- **operating system**:
- **client**: CLI | MCP (Claude Code, Codex, Cursor, other)

## Terminal result

- **state**:
- **error**:
- **failed_branches codes**:
- **contract_emitted**:

Do not paste the complete `final/controller-result.v1.json`; it can be several
megabytes. Extract only the relevant fields:

```bash
python -c "import json;d=json.load(open('final/controller-result.v1.json'));print(d.get('state'));print(d.get('error'));print([f.get('code') for f in d.get('failed_branches') or []])"
```

## Required issue packet

Attach `final/issue-packet.md` here. Review it first and remove credentials or
private source material, but retain the run id, error codes, affected branch
identities, reproduction command, and troubleshooting links.

If the runtime did not emit an issue packet, say so and include the exact point
at which the run stopped. Pre-run errors such as `UNDECLARED_LOCAL_SOURCE` do
not create a run directory.

## Expected vs actual

- **expected**:
- **actual**:

## Reproduction notes

Add the smallest safe command or MCP request that reproduces the failure. Remove
provider credentials, live-attempt tokens, and private research content.

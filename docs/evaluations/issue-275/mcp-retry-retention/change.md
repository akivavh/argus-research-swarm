# Issue #275 — retain the consumed infrastructure allowance after useful output

Status: supervising review accepted this follow-up on
`62dfdee1ce089e3bd47869c09194e95a0f17dc54` and authorized its publication.
The change and its evidence are separate from the previously published review
cut. No live execution or candidate activation is part of this follow-up.

The previous production correction was `e7fdd21982aa49d2ad2e4d4f8c82ede28f24775a`.
Its retained [code diff](../argus-final-code.diff), SHA-256
`a0bc556d556b32c749dc9c2ae85edb771915b9a8eecf8550d1916c283a72dd27`, describes
that earlier cut and does **not** include this follow-up. None of the 167 indexed
evidence files or their original digests was replaced.

## Failure and correction

`_aggregate_telemetry` rebuilt telemetry after a useful completion and omitted
`mcp_infrastructure_retries`. The consumed per-branch allowance disappeared from
the completed controller result and its checkpoint. The correction adds that
key to the existing preservation list. Retry limits, planning, usage accounting,
provider commands and native code are unchanged.

[delta.diff](delta.diff) contains the complete controller/test delta against the
published `62dfdee1` revision. It passes a forward check against that Git index
and a reverse check against the working tree. The source fingerprint and raw /
published evidence digests are recorded in [provenance.json](provenance.json).

## Behavioral evidence

The new regression uses the existing issue-275 readiness envelope and an offline
`ScriptedProvider` through the actual service. A pre-prompt MCP timeout consumes
the one infrastructure allowance; the same-UUID, full-task retry then delivers
a retained claim and 41 fixture tokens. The service completes and its receipt,
controller artifact and seal can be read back before the missing-key assertion
fails in [regression-red.log](regression-red.log).

With the correction, the consumed map survives telemetry aggregation, catalog
checkpoint serialization and the sealed controller artifact. Restoring that
checkpoint makes the planner reject another infrastructure retry and does not
recount usage. The final receipt retains the useful physical call and its measured
usage, and points to the controller artifact containing the map; this change
does not add a new receipt field. A timeout that submitted no prompt does not
manufacture an inference receipt or usage.

The issue-275 focused group passed **89 tests** in [focused-green.log](focused-green.log).
The final full-suite gate passed with **1,559 tests collected**, at
`2026-11-03T04:45:01.769169Z`. Its [log](gate.log) is empty because the successful
gate is quiet; [gate-receipt.json](gate-receipt.json) records the result. No
earlier gate is relabelled as this result.

The supervising review read the production change and complete regression,
checked the reverse patch and gate receipt, and independently ran the regression
with another Python environment importing this checkout: **1 passed in 2.82s**.
That review accepted the frozen source fingerprint before publication. The
restoration assertion checks the planner's rejection; it does not dispatch an
additional retry.

The native binary remains the previously frozen artifact with SHA-256
`f1a1d9273cb0cec2a4397f62917325e8718554dedf467906e6b1fbb8cee5e278`.
Its existing three native controls are retained and were not rerun: no binary,
native contract or build input changed. Live admission and real service
acceptance remain outstanding under the previously recorded spending boundary.

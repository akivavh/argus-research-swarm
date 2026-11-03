# Issue #275: 20-lens service execution

Refs #275. Run `rs_01M6GXD5VCVR7XYG84T4YBJ8H7` completed through the real
`ResearchService.start_research` and detached-worker path, using the isolated
native candidate. No direct-controller substitute, second run or campaign was
used. The immutable candidate was opted into only for this execution; the
installed/default client and instruction/hook configuration were not changed.

## Result

- **20 declared lenses, 20 first-attempt receipts, 30 physical receipts**,
  including seven same-session resumes.
- **30 MCP_READY snapshots and 30 clear native current-turn audits**; zero
  connecting reminders and zero unverified spans. Audits were recalculated
  from retained native exports and matched each receipt, including failed and
  empty attempts. The snapshots bind the same session UUID, native prompt UUID,
  typed UTC timing, native event/history members and their hashes.
- **213 tool calls; 6,595,469 recorded tokens**, all reconciled against the
  controller's counted usage. There was no unknown usage.
- **COMPLETED**, with **PARTIAL_PROVIDER_FAILURE** retained. Of 30 attempts,
  19 were application-COMPLETED and 11 FAILED: nine INITIAL_PHASE_EMPTY,
  one STRUCTURED_OUTPUT_ERROR and one REASSIGNMENT_EMPTY. An earlier
  application-COMPLETED attempt also recorded SOURCE_PARENT_MISSING during
  merge. Two member branches remained in the failure record.
- 103 sources, 157 claims/evidence packets and 51 retained artifacts. These
  counts do not certify every research conclusion or lens deliverable.
- `verify_run`: **valid=true, sealed=true, errors=[], 1,143 checked files**,
  seal digest MATCHED:
  `9f76eb009c5ffc2b4e9d5eee914aed70325dd55842364d619dd480243c10213b`.
- All **330 captured provider files** (11 for every physical receipt) were
  read fully through the public artifact API, paged where needed. Their bytes
  matched both local-file and indexed hashes. This includes failed attempts.

The source manifest records creation at `2026-11-03T14:35:57.694048Z`; the
controller completed at `2026-11-03T14:43:24.426123Z`. The final audit finished
at `2026-11-03T14:45:52.710984Z`. See [evidence.json](evidence.json) for each
receipt, native audit, captured-file hash and public read-back result.

## Admission and immutable bindings

The proposed request remains preserved in the original proposal. Its planning
estimate was 19,201,056 tokens. The live service instead selected one sealed
sample at the nearest width 19 and estimated **25,771,536**, exceeding the
requested **20,000,000** cutoff. The first admission check correctly rejected
`acknowledge_over_estimate=false` with USAGE_BUDGET_EXCEEDED; no run or provider
invocation was created by that rejection.

The actual request uses the existing native acknowledgement option. The
**only request change** was
`usage_budget.acknowledge_over_estimate: false -> true`. The actual request is
[request.actual.json](request.actual.json). Its canonical hash is
`d3524a13117b24112f88722b69992016deaa6aff41d3a6b6d830f882125ea63b`;
the proposed normalized request remains bound by
`a0786778ef0f1aabc7731b299aa79c25ba28c5b658f308ee19e6f23d1ddbdcd9`.

The acknowledgement affects admission only. The existing controller still
reads `max_total_tokens=20000000` for its runtime halt. This cutoff does not
immediately terminate active calls. An incomplete run stopped by the cutoff
would not establish the twenty-lens criterion. The cutoff was not reached in
this execution. Account billing observations remain private.

The worker matched code revision
`913617fbccc6dc862de3017e0e25c53e21a92e0d`, clean checkout, and operator-manifest
digest `b56b25eecda43ab029cc89dd2f948815fd88247f68a255b4f08316462cc5938b`.
Its binary was the ReadOnly `1.0.45 (c845c64290aa)` candidate, SHA-256
`f1a1d9273cb0cec2a4397f62917325e8718554dedf467906e6b1fbb8cee5e278`.
The exact 20-member roster stayed at
`624d7ad09cf3f54643b0a34693cf6944e3d2dcc05cf2a197a23d3442f589e306`.
All profile pins, the archived request/roster and candidate configuration matched
their pre-launch bindings. Raw manifests, preflight, exports, billing results,
errors and both requests remain retained privately; public evidence omits local
paths, credential references and account billing values.

## Interpretation and remaining decision

This meets the live replication criterion for the isolated candidate:
twenty declared lenses, with no connecting reminder in any of the thirty
audited current-turn spans. Ordinary empty turns still occurred while MCP was
ready. They are not evidence of this readiness defect, nor are they hidden by
the successful seal. There is no same-question baseline here, so this run does
not establish a lower empty-output rate or a research-quality improvement.

No live MCP infrastructure retry was needed. The reconnect/spoofing/shared
allowance controls remain the separately retained offline validations; this
run does not replace them. Code and tests were unchanged, so the already-green
1,559-test gate at `2026-11-03T04:45:01.769169Z` was reused, rather than rerun.

PR299 and issue #275 remain open pending integration and the runtime rollout
decision. The installed 1.0.46 default is not silently replaced by this custom
native build. The result supports the tested opt-in path; it does not prove
readiness enforcement for ordinary runs still using the installed default.
There was no automatic rerun to remove the retained provider failures.

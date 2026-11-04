# Issue #275 — isolated implementation and offline validation

Update, 2026-11-03: the [20-lens service test](live-canary-2026-11-03/README.md)
completed with a valid seal and 30 clear native current-turn audits. Its partial
provider failures, admission change and runtime limits are retained explicitly.
The text below describes the earlier offline publication; live admission was
subsequently completed for this single isolated-candidate execution.

Status: isolated native build, lifecycle checks and the integrated adapter gate
passed, with 1,559 tests collected after the retry-retention follow-up. Independent
review is complete for the three original findings and that follow-up.
Live admission remains blocked by the weekly-spending boundary and
outstanding real service acceptance. No candidate executable
has been activated. No external inference provider was called; inference fixtures
use local mock endpoints. The installed Grok executable, default pin,
global PATH, credentials, configuration and historical sessions are unchanged.

Validation was paused by the operator and resumed after checking that no owned
compiler process remained. Interrupted or partially completed work is not a
passing validation. Failure logs are retained separately from passing checks.

## Sources and controlled build inputs

- Official source: [xai-org/grok-build at
  2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8](https://github.com/xai-org/grok-build/tree/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8),
  Apache-2.0. Its Cargo package is 1.0.45; it is a separate compatibility candidate
  from the installed 1.0.46 build, not a reconstruction of that binary.
- Argus baseline: `5d6e8b593d6fa2801f7e6563256a9d56e098778e`.
- Rust 1.94.0, rustc `4a4ef493e`, cargo `85eff7c80`, MSVC Build Tools 2022.
  Cargo/rustup homes and PATH changes are process scoped. Builds use one or two
  jobs with memory observations, and separate target directories for each tree.
- The original lock failed **before #275**: `cc 1.2.48` used a Windows constant
  exported as `i32` by `find-msvc-tools 0.1.13`, where `custom_flags` needs `u32`.
  Native Cargo resolution updates only `find-msvc-tools` to 0.1.14, with registry
  checksum `aedcfb3409746eddb02b9e19ebda1c3394f759a152e48ee875a0844d1b955484`.
  The official [0.1.14 changelog](https://github.com/rust-lang/cc-rs/blob/find-msvc-tools-v0.1.14/find-msvc-tools/CHANGELOG.md)
  names the re-export compatibility correction. No registry-cache code was edited.
- Protoc 29.3, matching the source's DotSlash manifest. The source's documented
  `PROTOC` override selects the official Windows release in the isolated toolchain.
  [Official asset](https://github.com/protocolbuffers/protobuf/releases/download/v29.3/protoc-29.3-win64.zip)
  SHA-256: `57ea59e9f551ad8d71ffaa9b5cfbe0ca1f4e720972a1db7ec2d12ab44bff9383`.
  This is the observed download hash; the old release API did not publish a digest.
- A second baseline failure identified Unix-only `/dev/stdout` and `/dev/null`
  in `xai-proto-build`. The reviewed build-only patch uses already-depended-on
  `TempDir` files, reads protoc's dependency output and retains dependency existence
  checks plus `cargo:rerun-if-changed`. Both source trees use the same build patch
  and updated lock. Their file hashes after rustfmt are respectively
  `22fdc6850c5e898b41d26f3acd472fbe6e8b0d3104bced55dba1a8bbed4ec462` and
  `5e22931f0c48f44a9652c89669261c19f5a219847aadfb37a05f796b81d19812`.

The original source and lock remain available in Git. The source README requests
package-targeted Cargo commands and calls Windows a best-effort build host.
The build corrections are controls on both trees, not evidence of the MCP fix.

The first attempted candidate test used the control's target directory. It ran
only the seven baseline tests despite five additional strict tests in candidate
source; Cargo reused the wrong artifact. That execution is **invalid as candidate
evidence**. Candidate compilation now uses a different target directory. A test
list naming the new tests and the selected test executable's digest are required
before accepting its result.

Earlier installed-binary ACP controls were recovered from selected retained tool
records, without rerunning them. Both initialize/authenticate and create a native
session with the requested UUID; neither sends `session/prompt`. A fake MCP server
delayed four seconds was reported ready by a native status notification after
5.328 seconds. Another fake server delayed twelve seconds was still pending when
the **client's** two-second wait ended after 2.156 seconds. That is not a native
two-second handshake timeout. [Inputs and selected results](acp-controls.json)
retain their original hashes, native methods and exact observations.

## Observed checks so far

| Check | Actual result |
| --- | --- |
| Original-source pager MCP tests / original lock | Compile failure in `cc`; no behavior exercised |
| Original source / compatible lock / no Windows protoc | Build-tool failure; no behavior exercised |
| Original source / official protoc / Unix build glue | `/dev/stdout` failure; no behavior exercised |
| Protoc imported dependency and output target containing spaces | Exit 0; dependency file names both input files |
| Protoc missing import | Exit 1; missing import diagnosed |
| `cargo test --locked -p xai-proto-build --lib` | 2 passed |
| `cargo test --locked -p xai-grok-session-events --lib` before extra identity serialization test | 16 passed; enum compiles, does not establish runtime injection behavior |
| Base `cargo test --locked -p xai-grok-pager --lib headless::mcp_init::tests` | 7 passed; repeated after normalizing the common build patch |
| Argus targeted parser/provider/controller/isolation/roster/empty/reconciliation regressions | 260 passed |
| Candidate pager MCP group, with hermetic test homes | 12 passed; list and executable digest retained |
| Candidate CLI strict-deadline parser | 1 passed; the identical added test fails behaviorally on baseline |
| Native session-event crate with typed identity/reminder events | 17 passed |
| Native shell reminder/lifecycle group | 13 passed; accepted prompt identity exercised through the real turn handler |
| Strengthened native ready/restart reminder proof | 1 passed, using a real ACP SDK handshake and native resolved/ready status snapshot before restart |
| Final immutable candidate, native headless lifecycle | 3 passed: first prompt plus same-UUID resume; timeout; auth/malformed MCP |
| Baseline and candidate local Argus isolation preflight | PASS, with identical 16 MiB PE stack reserve and 4 KiB stack commit |
| Existing Windows transport and image-bridge assertions | 5 and 4 passed respectively |
| Existing asset retention assertions | 2 passed, 1 failed: Windows privilege 1314 when creating a symlink; not skipped or weakened |
| Argus frozen initial implementation after integrating main's 21 property tests | 1547 collected, gate green |
| Review corrections | 11 focused checks passed; final integrated gate green, 1558 collected at 2026-11-03T02:12:54.797574Z |

The Python logs retain genuine red tests before implementation: accepting the
wrong prompt UUID as `clear`, missing capability checks, shared retry allowance,
checkpoint reconstruction, malformed status types, native trace reconciliation
and usage receipts when worker output is missing. An initial import failure only
established that the new module did not exist; it is not a behavior reproduction.

## Implemented adapter contract

`GrokCLIProvider(require_mcp_ready=True, isolation_context=...)` is explicit opt-in.
The existing exact executable hash/version/build/channel isolation still applies.
The service has a separate operator-only manifest reference and digest; request,
roster and model fields cannot select a runtime. No manifest has been activated,
and the default pin remains 1.0.46. Strict capability markers
are sealed and independently revalidated only in this mode, so old binary
preflight receipts remain valid under their original contract.

The candidate command adds `--require-mcp-ready --mcp-ready-timeout-secs 120` for
WEB, ASSIGNED and NONE, preserving permission mode, sandbox, schema, model,
session and tool restrictions. Native pre-prompt errors are retained once before
any ambiguous reconciliation. No token or money amount is inferred from them.

Post-ready empty classification reads only exact native archive members, under
the existing resource bounds. It requires current-turn history, a native
`PromptIdentityBound` event matching the readiness prompt ID, and a complete turn
span. `clear` requires the same prompt identity proof as `connecting`. The latter
also requires the real runtime's connecting-reminder event and typed synthetic
history row, matching IDs, server allowlist and exact reminder digest. Quoted
model/tool/web content, prior turns, missing streams, wrong IDs and duplicate or
unsafe archive members cannot authorize the infrastructure retry.

One shared retry per branch covers a verified pre-prompt timeout or a verified
post-ready zero-tool empty attempt. It resumes the same UUID with the full task,
preserves method/request/focus/seeds/tool policy and budget ceilings, and records
the failed physical attempt before planning the next. It does not count as an
empty-ladder miss. Genuine empty attempts retain the existing five slots.
Unverifiable history stops with `MCP_HISTORY_UNVERIFIED` and no automatic retry.
Post-ready usage comes from actual retained telemetry and is never set to zero.
Usage exhaustion or unobserved live usage prevents another dispatch.

Successful nonempty work keeps its diagnostic and is not discarded or retried.
Reconciliation can recover readiness only from validated retained stdout and
native trace bytes. Older receipts omit the new optional fields.

## Review corrections and retained failures

The original Argus cut `8a37d05b5ab3a7e5db5d2487dcff00f69ee80ed6`, diff
`e43d13c74d8695ecd81235acad370b7900d5356b483d64118100844145964cbe`,
passed its suite but independent review found three live blockers. They are
recorded as genuine red tests before correction:

- Invalid readiness proof discarded already-reported usage. The terminal and
  error now retain actual telemetry or an explicit unknown before returning;
  budget exhaustion or unknown usage prevents follow-up dispatch. No zero is
  manufactured, and checkpoint accounting remains idempotent.
- Eager runtime validation blocked archived reads after executable removal.
  The service freezes the operator's two environment references at construction,
  then validates them only on start, continue, resume or worker execution.
  Terminal get/list/read/verify remains available. Binding uses the catalog's
  native archive path, including when the injected catalog has another root.
- Failed-call receipts listed only five of eleven captured files, and a clear
  missing-output failure could lose its first receipt before ordinary retry.
  Success and failure now reuse the same captured-input map. A session/attempt
  bound failure receipt is retained before retry planning and wave refill. Real
  service finalization, artifact listing/read-back and seal verification exercise
  all eleven files without inventing worker output.

The first integrated correction gate collected 1558 and blocked on legacy #169
because the new resume check used `Service.root` instead of the catalog archive.
That regression was reproduced separately and corrected. The selected legacy
case and all operator-candidate tests then passed 29/29. Earlier fixture setup
errors are retained but are not claimed as behavior reproductions.

The prior reviewed Argus code cut is `e7fdd21982aa49d2ad2e4d4f8c82ede28f24775a`,
based on main `8168df2` (merged through `2ab6e8e`). Its retained code diff is
[argus-final-code.diff](argus-final-code.diff), SHA-256
`a0bc556d556b32c749dc9c2ae85edb771915b9a8eecf8550d1916c283a72dd27`.
Independent re-review confirmed the three corrections; none remains an open
review finding. That historical diff does not include the subsequent follow-up.

The current code also includes the [MCP retry-retention follow-up](mcp-retry-retention/change.md),
with its separate [delta against published `62dfdee1`](mcp-retry-retention/delta.diff)
and [provenance](mcp-retry-retention/provenance.json). Telemetry aggregation now
retains the consumed infrastructure allowance after useful output. The restored
planner rejects another infrastructure retry. The 89 focused tests and final
gate with 1,559 collected passed; supervising review also accepted the delta
after an independent regression run. The original 167 indexed evidence files
and their digests remain intact. Native binary bytes and controls are unchanged.

## Frozen native artifact and Windows build boundary

Native commits are `4a7c656` for build inputs,
`e5498cf` for the common test portability patch, and
`c845c64290aaae607c4e2994ac6b82843a30acd8` for readiness and tests.
The complete patch against upstream `2bdd1d6` is
[upstream-candidate.diff](upstream-candidate.diff), SHA-256
`cbc0e314fde22af8c321b6ebfe35a64d73daa78ee719402298e75a6531b3f2c5`.

The stock debug executable initially overflowed its 1 MiB Windows main stack,
including for `--version` before any MCP behavior. Both trees now use the same
binary-only native build argument:

```text
cargo +1.94.0 rustc --locked -j 2 -p xai-grok-pager-bin --bin xai-grok-pager -- -C link-arg=/STACK:16777216
```

This preserves the target's existing CRT and unwind flags. MSVC documents
[/STACK](https://learn.microsoft.com/en-us/cpp/build/reference/stack-stack-allocations)
and Cargo documents [passing options only to the selected target](https://doc.rust-lang.org/cargo/commands/cargo-rustc.html).
The upstream shell's existing `block_on_session_turn` helper already uses 16 MiB
because its turn futures overflow a default test stack. The observed PE commit
remains 4096 bytes. This is a controlled Windows build adjustment, not proof of
general platform compatibility.

The final executable reports `1.0.45 (c845c64290aa)`, SHA-256
`f1a1d9273cb0cec2a4397f62917325e8718554dedf467906e6b1fbb8cee5e278`.
The three headless controls ran on a separate read-only copy, with the digest
recorded before and after execution. Native isolation preflight passed. Actual
native local trace exports from first prompt and resume also passed Argus's
current-turn/prompt-identity audit as `clear` with the adapter's existing
`--verbatim` argument. A non-verbatim control remained unknown because native
`<user_query>` framing changes the user row; the parser was not relaxed.

One formatter invocation accidentally used the rustup shim without the isolated
home variables and initialized the default rustup home. The full resulting tree
was preserved in quarantine; no contents were destroyed. Its inventory contains
only one 1.94.0 toolchain and its update hash, with empty download/temp directories.
There is no pre-invocation absence snapshot, so exact prior absence is not claimed.
Subsequent formatter calls use the real isolated executable and explicit homes.

## Pending acceptance work

Application, compilation and testing of the isolated copies were already
authorized and have been performed. That authorization is not being requested
again. Service-level live acceptance remains outstanding. Native
tests use a loopback model catalog with explicit `grok-4.6` alias and
`grok-4.6-build` backend; they do not verify the current external catalog or
paid-service behavior. Config-only detached-worker tests are partial evidence,
not the required live service result. No issue completion is claimed here.

The required 20-lens real canary remains blocked. The reviewed native billing
surface exposes `creditUsagePercent` and `currentPeriod`, but no established
reservation or maximum backend charge per call. A dated 49% reading does not
reserve 31 percentage points below the 80% weekly ceiling. The 20M-token cutoff
is checked after receipts, while other calls may already be active; local
cancellation does not bound backend charges. No conversion or arbitrary margin
establishes safe weekly admission here.

The pinned source's `handle_get_billing` deserializes a typed
`BillingConfigResponse` without `flatten`
([source](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/extensions/billing.rs#L100)).
This limits the conclusion to the reviewed surfaces; it does not prove that
unmodeled backend fields or controls do not exist globally. No quota refresh,
calibration or provider call is part of this offline publication.

Twenty runs without a reminder do not
exercise the injected retry or spoofing controls and cannot substitute for them.
The concrete request, 20-member roster, snapshots and native service consistency
check are in [canary-plan.md](canary-plan.md). They are proposed artifacts only:
the live template/profile registry, operator manifest and run state are untouched.

Rollback is removing the opt-in provider construction and continuing to select
the existing installed executable/default pin. No session migration or global
binary replacement is part of this implementation.

Published evidence replaces local task paths with placeholders and normalizes
text line endings to LF. Digests refer to repository blob bytes; a local Git
checkout with automatic CRLF conversion can have different filesystem bytes.
The original captured evidence is retained locally, with original and published
digests in [redaction-index.json](redaction-index.json). Diff artifacts retain
their exact canonical content and reproduce against the stated revisions.

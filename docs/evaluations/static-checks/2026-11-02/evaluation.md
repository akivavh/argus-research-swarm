# Issue 267 — report-only static-check evaluation

Reference: `0fe028771ad83698fce3722eb71c245bf7928ad0`, 2026-11-02. The tracked tree stayed unchanged. No enforcement, product changes, instruction changes, model/provider calls, or GitHub writes were performed. All experiments and raw reports remain in this evaluation's ignored output directory. Paths below are repository-relative.

Final evaluation dispositions are report-only for Ruff lint/style/complexity, basedpyright standard mode and the explored native baseline, import graphs/trial contracts, Vulture, calibrated deptry, owned-Python jscpd, uv cooldown, size diagnostics, flake plugins, attributes and Gitleaks. DROP deadcode as a default gate and DROP broad vendor-clone blocking. These dispositions follow the measured native behavior and inspected false positives; external documentation/license metadata are orientation, not evidence authorizing adoption. Evaluation completion does not require installing gates. Product adoption, enforcement and any new Argus research run remain separate.

## Reference and enforcement limit

The 0fe0287 evaluation measured 218 owned Python files. Later main `5d6e8b593d6fa2801f7e6563256a9d56e098778e` (after PR #294) has 226; 4 modules and 9 test files changed. `reference-context.json` retains that native Git inventory. These results remain a historical evaluation of the stated reference, not a current enforcement baseline. No check was rerun against later main while publishing this package.

## Native state and reproducibility

- `pyproject.toml` configures pytest and packaging, not Ruff, a CLI type-check gate, import contracts, Vulture, deptry, or a hook manager. `.grok/lsp.json` declares `pyright-langserver`, and that executable was found on PATH; the editor integration is not a CLI/CI gate. `core.hooksPath` was unset and no non-sample native Git hooks were found in the shared clone.
- Existing `.grok` guards and `scripts/verify_gate.py` are separate controls. This evaluation did not disable them, claim they were trusted/active in its new worktree, or change skips/xfails.
- CI currently installs pinned uv 0.12.6, runs `uv sync --locked --extra test`, then `uv run pytest -q` on Windows/Linux Python 3.13. The issue's historical CI-outage premise is stale: three completed main CI runs on 2026-11-02 were successful; the reference commit's run was still in progress at the initial check.
- Initial environment: `uv sync --locked --extra test`, CPython 3.14.7, pytest 9.1.1. Static type analysis used that project's interpreter and 218 Python files. Git 2.55.0.windows.3. Installed bootstrap uv was 0.11.24; resolver comparisons explicitly used uv 0.12.6 to match CI.
- Tools were version-pinned with `uvx --from NAME==VERSION COMMAND`, except native gitleaks 8.30.1, isolated official git-sizer 1.5.0, `npx --yes jscpd@5.4.2`, and pytest plugins. No `--fix`, `--add-noqa`, format write, gate installation, or source refactor ran on the project.
- Raw commands, stderr, JSON, baselines, full pytest node order/durations/JUnit, and exit statuses were retained privately in the original evaluation. This durable package publishes only the selected normalized evidence listed in README.md; the 132-entry raw-output-index.json is an inventory/hash record and does not publish all original bytes.

## Versions, maintenance evidence, licenses

Dates are release/artifact dates observed from the official package index or release page, not a prediction of future maintenance. See `tool-metadata.json` and the linked primary sources.

| Tool | Version | Observed release/artifact date | License | Final evaluation disposition |
|---|---|---|---|---|
| [Ruff](https://docs.astral.sh/ruff/) | 0.17.3 | 2026-10-27 | MIT | Report-only: lint/style/complexity |
| [basedpyright](https://docs.basedpyright.com/latest/benefits-over-pyright/baseline/) | 1.40.2 | 2026-10-04 | [MIT](https://raw.githubusercontent.com/detachhead/basedpyright/main/LICENSE.txt) | Report-only: standard mode + explored native baseline |
| [Import Linter](https://import-linter.readthedocs.io/en/stable/) | 2.15 | 2026-09-04 | BSD-2-Clause | Report-only: graph + trial contracts |
| [Vulture](https://github.com/jendrikseipp/vulture) | 2.16 | 2026-03-25 | MIT | Report-only; no automatic deletion |
| [deadcode](https://github.com/albertas/deadcode) | 2.4.1 | 2024-08-09 | [AGPL-3.0](https://raw.githubusercontent.com/albertas/deadcode/main/LICENSE) | DROP as a default gate |
| [deptry](https://deptry.com/) | 0.25.1 | 2026-03-18 | MIT | Report-only with native first-party/dev-group configuration |
| [jscpd](https://github.com/kucherenko/jscpd/blob/master/docs/ci-and-hooks.md) | 5.4.2 | 2026-10-20 | MIT | Report-only on owned Python; DROP broad vendor clone blocking |
| [uv](https://docs.astral.sh/uv/reference/settings/#exclude-newer) | 0.12.6 | 2026-08-25 version build | MIT/Apache-2.0 | Report-only cooldown comparisons |
| [pytest-randomly](https://github.com/pytest-dev/pytest-randomly) | 5.0.0 | 2026-09-01 | MIT | Report-only diagnostic, explicit seed |
| [pytest-rerunfailures](https://github.com/pytest-dev/pytest-rerunfailures) | 16.7 | 2026-09-17 | MPL-2.0 | Report-only diagnostic; retain first failures |
| [pytest-flakefinder](https://github.com/dropbox/pytest-flakefinder) | 1.1.0 | 2022-10-26 | Apache-2.0 | Report-only diagnostic; limited trial noted |
| [pytest-timeout](https://github.com/pytest-dev/pytest-timeout) | 2.4.0 | 2025-05-05 | MIT | Report-only diagnostic; Windows termination limit noted |
| [pre-commit-hooks](https://github.com/pre-commit/pre-commit-hooks) | 6.0.0 | 2025-08-09 | MIT | Report-only size diagnostics |
| [pre-commit](https://pre-commit.com/) | 4.7.0 | 2026-10-12 | MIT | Report-only bypass evaluation; no security-boundary claim |
| [git-sizer](https://github.com/github/git-sizer) | 1.5.0 | 2021-11-16 | [MIT](https://raw.githubusercontent.com/github/git-sizer/v1.5.0/LICENSE.md) | Report-only repository-size diagnostics |
| [Gitleaks](https://github.com/gitleaks/gitleaks/releases/tag/v8.30.1) | 8.30.1 | 2026-03-21 | [MIT](https://raw.githubusercontent.com/gitleaks/gitleaks/v8.30.1/LICENSE) | Report-only; no gate installation |

The type-checking option was basedpyright because its baseline is supported by the checker itself. No separate mypy-baseline processor was necessary. Prior issue research identified baseline options; no duplicate checker was installed solely to repeat that comparison.

## Ruff lint, format and function limits

Commands (report directory abbreviated as `$OUT`):

```text
uvx --from ruff==0.17.3 ruff check --isolated . --output-format json --output-file $OUT/ruff-isolated-default.json
uvx --from ruff==0.17.3 ruff check --isolated . --extend-select C901,PLR0912,PLR0915,TID251,BLE001,S110,RUF100,PGH003,PGH004 --output-format json --output-file $OUT/ruff-isolated-extended.json
uvx --from ruff==0.17.3 ruff check --isolated --preview --select PLR0913,PLR0917,PLR0916,PLR0914,PLR1702,PLR0911 . --output-format json --output-file $OUT/ruff-isolated-function-limits.json
uvx --from ruff==0.17.3 ruff format --isolated --check .
uvx --from ruff==0.17.3 ruff format --isolated --check research_swarm scripts tests --output-format json
```

All exits were 1 because findings existed. `--isolated` and effective-settings runs agreed; the broad default selection belongs to this tool version, rather than an unrecorded repository configuration. Default lint: **490**; extended: **847**. All 847 lint diagnostics refer to `.py` files. The extension adds C901=168, PLR0912=103 and PLR0915=86 (357 additional findings). TID251=0, PGH003=0, PGH004=0; no banned-API policy was configured, so zero TID251 findings is not evidence of a useful ban.

Complete extended counts (default has the same counts except the three complexity rules are absent):

| Rules | Counts |
|---|---|
| I001, C901, ISC004, PLR0912, PLR0915 | 93, 168, 15, 103, 86 |
| UP035, UP017, PYI034, UP037, F841 | 28, 36, 3, 30, 11 |
| PIE810, S112, BLE001, F401, FURB162 | 12, 3, 57, 34, 10 |
| UP012, TRY203, SIM102, SIM117, PLR0124 | 6, 3, 13, 5, 2 |
| PLR1730, RUF022, FURB167, SIM114, TRY004 | 1, 8, 42, 3, 6 |
| RUF059, B023, FURB188, UP022, B010 | 6, 1, 1, 1, 1 |
| FLY002, PLC0206, SIM103, FURB192, RUF012 | 1, 1, 2, 1, 2 |
| PLW0406, PLW1510, S110, FURB136, C401 | 1, 7, 2, 1, 1 |
| RUF100, SIM401, RUF046, RET501, PLR1711 | 12, 1, 1, 1, 1 |
| PLC0208, RUF015, F811, RUF007, SIM118 | 2, 4, 1, 2, 2 |
| B009, PLR0402, PIE807, C408 | 1, 3, 7, 2 |

Additional preview function limits: **273** — PLR0914=109, PLR0913=86, PLR0911=21, PLR0917=23, PLR0916=20, PLR1702=14. Counts are structural signals, not demonstrated correctness defects.

Format: **242/1010** discovered files would change at repository scope, including Markdown code examples; **192/218 owned Python files** would change when scoped to `research_swarm scripts tests`. The 50 additional Markdown files include pinned upstream material. A repository-wide formatter would therefore have an inappropriate ownership scope.

Sample labels throughout this report: **TP** = accurate review candidate; **FP** = intentional/framework/configuration behavior unsuitable for automatic blocking; **U** = unresolved usage or policy. Samples are purposive, not a random population estimate. A metric TP is not authorization to refactor.

| Lint sample | Label | Manual assessment |
|---|---|---|
| catalog.py:65 F401 | TP | Imported `specialist_profile_content_sha256` has no access in this module. |
| archive.py:301 F841 | TP | `destination` binding is unused; the `_safe_relative` validation call itself must remain. |
| tests/test_client_selected_controller.py:1973 F811 | TP | Repeated `CompilationError` import shadows the unused earlier import. |
| local_sources.py:308 B023 | FP | `charge` reads the current loop index and is called synchronously within that iteration; no escaping callback was found. |
| capability_usage.py:652 BLE001 | U | Cross-catalog lookup intentionally continues on failure; broad failure/permission semantics need policy review. |
| service.py:3006 S110 | U | Best-effort metadata write is followed by the original engine-refusal exception; swallowing that write failure merits review. |
| adversarial_verification.py:35 C901 | TP | Native metric 11>10; validation branching is real, not evidence of a bug. |
| adversarial_verification.py:328 PLR0912 | TP | Native metric 14>12; source selection branches are real. |
| capacity_live.py:337 PLR0915 | TP | Native metric 73>50; the calibration routine has substantial orchestration. |
| scripts/materialize_agency_agents_candidates.py:14 RUF100 | FP | E402 suppression protects a deliberate import after path bootstrap; it is reported because E402 is not enabled in this selected rule set. |

Lint sample: 6 TP, 2 FP, 2 U. Do not apply blanket F401 fixes to compatibility/re-export surfaces without review. Ruff's [baseline request remains open](https://github.com/astral-sh/ruff/issues/1149); CLI help exposes `--add-noqa`/per-file ignores, not a native baseline file. No suppressions were written.

| Extra limit sample | Observed metric | Manual assessment |
|---|---|---|
| agency_agents_catalog.py:626 PLR0914 | 16>15 locals | Multi-artifact builder; TP metric, review-only. |
| builtin_profiles.py:17 PLR0913 | 7>5 args | All seven are keyword-only schema-construction fields. |
| capability_usage.py:484 PLR0911 | 10>6 returns | Explicit capability dispatch; early returns aid separation. |
| catalog.py:1341 PLR0917 | 7>5 positional | Public creation API includes identity and attachment inputs. |
| catalog.py:2398 PLR0916 | 7>5 Boolean tests | Receipt identity/hash checks deliberately fail closed together. |
| catalog.py:3548 PLR1702 | 6>5 nesting | Locked transactional access-ledger replay checks. |
| controller.py:345 PLR0911 | 9>6 returns | Pure empty-output classifier preserves distinct conditions. |
| controller.py:1142 PLR0913 | 12>5 args | Most seams are keyword-only dependency injection. |
| controller.py:1176 PLR0913 | 7>5 args | Resume/input/roster/source inputs remain distinct. |
| controller.py:1176 PLR0914 | 33>15 locals | Main execution loop is large; no extraction performed. |

All ten are true metric findings; whether to block new code at these defaults is a separate design decision. `PLR0913` and `PLR0917` are not interchangeable, as the keyword-only example demonstrates.

Ten formatter samples were manually inspected at the first changed hunk, and original/formatted ASTs were also compared in memory. All ten had equal ASTs: adversarial_verification.py:56, agency_agents_catalog.py:279, archive.py:16, builtin_profiles.py:143, campaign_policy.py:104, capability_usage.py:35, capacity_live.py:113, catalog.py:75, cli.py:16, client_catalog.py:72. Changes concern wrapping/parentheses/import/list layout (10 TP style deviations, zero demonstrated semantic defects). This does not prove every edit in all 192 files safe; no files were formatted in place.

## Type checking and the native baseline

```text
uvx --from basedpyright==1.40.2 basedpyright research_swarm scripts tests --pythonpath .venv/Scripts/python.exe --outputjson
uvx --from basedpyright==1.40.2 basedpyright research_swarm scripts tests --pythonpath .venv/Scripts/python.exe --writebaseline --baselinefile $OUT/basedpyright-baseline.json
uvx --from basedpyright==1.40.2 basedpyright research_swarm scripts tests --pythonpath .venv/Scripts/python.exe --baselinefile $OUT/basedpyright-baseline.json --outputjson
```

Recommended defaults: **218 files, 721 errors + 18,588 warnings = 19,309 diagnostics**, exit 1. Native baseline: **0 errors/0 warnings**, exit 0. A report-only native config using `typeCheckingMode=standard` reduced this to **342 errors + 2 warnings = 344** without changing source. Unannotated function bodies were analyzed; `--skipunannotated` was not used.

Complete recommended counts are in `counts.json` (47 diagnostic categories), including Any=7997, explicit Any=3003, unknown variable=1415, unknown argument=1376, unknown member=1837, unused call result=1311, argument type=371, optional member access=61, import cycles=19. Complete standard counts: assignment=4, argument=189, optional operand=4, attribute access=14, possibly unbound=10, optional member access=61, incompatible override=1, return=10, call=9, optional call=1, redeclaration=3, index=7, missing imports=2, missing module source=1, wildcard import=1, optional subscript=22, operator=5.

| Type sample | Label | Manual assessment |
|---|---|---|
| adversarial_verification.py import cycle | U | The dependency chain exists, but function-local imports avoid equating it with a failing import-time cycle. |
| adversarial_verification.py:35 Any parameter | FP | The host accepts dynamic JSON and validates its shape; broad Any prohibition is a policy choice. |
| adversarial_verification.py:42 unknown set element | FP | Schema-validation scratch set from the dynamic input boundary, not demonstrated bad runtime behavior. |
| capability_usage.py:135 int(object) | U | Host telemetry normally supplies counts; the broad Mapping type does not prove the conversion safe for all inputs. |
| contracts/compiler.py:49 nested sample.get | U | Expected host verification object shape is stronger than its declared Mapping value type. |
| controller.py:2730 possibly unbound reconciled | FP | The same `exc.ambiguous` condition guards assignment and later use; both reconciliation branches assign it. |
| host_fetch.py:56 set return type | FP | Socket address types are broader than the DNS IPv4/IPv6 use here; review annotation precision rather than infer a network defect. |
| youtube_harvest.py:106 missing av | FP | `av` is an optional media dependency, deliberately absent from the base+test environment. |
| archive.py:646 protected _safe_relative | FP | Same-module host validation helper reuse is deliberate. |
| catalog.py:65 unused import | TP | Agrees with Ruff's unused import finding. |

Sample: 1 TP, 6 FP, 3 U for an automatic blocker. Baseline feasibility was additionally tested in a disposable two-file project: freeze one existing assignment error, then analyze both files; the existing error stayed suppressed and the new file produced exactly one `reportAssignmentType` error, exit 1. An earlier hidden-directory trial analyzed zero files and was rejected as invalid; verbose output identified ancestor configuration/default hidden excludes. The valid trial uses its own native `pyrightconfig.json`, analyzes 1/2 files as expected, and retains all attempts.

## Import Linter on the real graph

Native Grimp API inventory: **62 modules, 225 direct dependency edges**. The CLI has no graph JSON export, so its supported graph API was used to retain module/edge/import-line details. `lint-imports --config $OUT/import-contracts.ini --no-cache --show-timings --verbose` exited 1.

| Candidate contract | Native result | Reported chains |
|---|---|---|
| Contracts cannot depend on orchestration/adapters | Broken | 3: controller=1, provider=2, service/CLI/MCP=0 |
| Adapter → service → controller → provider → catalog → record → model → policy layers | Broken | 6 chains over 5 disallowed module pairs |
| CLI/MCP independence | Broken | 1 chain |

These are trial contracts derived from module responsibilities and the measured graph, not previously approved repository architecture. No ignored imports or enforcement configuration was added.

Ten manually inspected graph samples: compiler→controller:16 (runtime compiler helpers); compiler→adversarial_verification:38 (verification notes); models→intake:661 (delayed request validation); intake→tool_policy:43 (tool-policy validation); tool_policy→provider:273 (ProviderError); catalog→local_sources:39 (frozen source bundle); local_sources→retention:226 (delayed canonicalization); retention→provider:24 (ProviderArtifact); record→service:583 (existing report projection helpers); CLI→MCP:1072 (the `mcp` CLI command). All ten are real links. Their existence does not make all ten undesirable dependencies. The CLI/MCP independence contract is unsuitable as written because it would prohibit an intended command; drop that candidate, keep architectural reporting for the others. Several other links are deliberate reuse/delayed imports and require design agreement before a layer gate.

## Dead code: Vulture and deadcode

```text
uvx --from vulture==2.16 vulture research_swarm scripts tests
uvx --from deadcode==2.4.1 deadcode research_swarm scripts tests --no-color
uvx --python 3.13 --from deadcode==2.4.1 deadcode research_swarm scripts tests --no-color
```

Vulture: **102 findings**, exit 3; 97 at confidence 60%, 5 at 100%. deadcode fails on Python 3.14 with `AttributeError: ast.Str`; on Python 3.13 it prints **98 findings** (DC01=50, DC05=4, DC04=17, DC02=27), but exits **0**. There are **92 exact path/line/name overlaps**, retained in `dead-code-overlap.json`. Thus deadcode's exit status alone is not an appropriate gate in this invocation.

The same ten overlap samples were manually checked for both tools:

| Sample | Label | Evidence |
|---|---|---|
| catalog.py:374 row_factory | FP | sqlite3 consumes the configured connection attribute in native code. |
| host_fetch.py:37 redirect_request | FP | Override of the urllib redirect-handler callback. |
| mcp_server.py:31 client_session_id | FP | TypedDict schema key, not an ordinary unused variable. |
| controller.py:931 worker_id | FP | Dataclass field retained through serialization/compatibility. |
| contracts/compiler.py:1408 _ledger_reason | TP | Private function; only its definition found in production, scripts, tests and docs. |
| host_fetch.py:473 _unpaywall_pdf_url | TP | Unreferenced singular wrapper; plural API is used. |
| live_execution.py:981 _batch_branches | TP | Unreferenced private wrapper around the group helper. |
| tests/test_specialist_profiles.py:40 semantic_sha256 | TP | Uncalled test helper in repository references. |
| catalog.py:2135 record_branch | U | No internal call found; public method can have external callers. |
| catalog.py:3140 register_artifact | U | Public compatibility alias; absence of internal calls is not deletion authority. |

Each sample: 4 TP, 4 FP, 2 U. Intersection is useful for triage, but the tools agree on the four false positives too. No code was deleted and no logging was inserted. Vulture remains useful in report mode; the measured Python-3.14 failure, exit 0 with 98 findings on Python 3.13, and shared false positives justify DROP as a default gate. License metadata are retained separately as orientation.

## deptry

Run in the project environment, since [deptry requires access to installed dependency metadata](https://deptry.com/), rather than relying on its isolated tool environment:

```text
uv run --no-sync --with deptry==0.25.1 deptry . --json-output $OUT/deptry.json --no-ansi
uv run --no-sync --with deptry==0.25.1 deptry . --known-first-party schemas --known-first-party repo_root --optional-dependencies-dev-groups test --json-output $OUT/deptry-calibrated-current-flag.json --no-ansi
```

Default: **6** (DEP001=3, DEP002=2, DEP003=1), 86 files scanned, exit 1. Calibrated: **1 DEP002**, exit 1. All six findings were checked (fewer than ten):

| Finding | Label | Assessment |
|---|---|---|
| pydantic-settings DEP002 | TP | No direct project import found; removal still needs dependency-policy review. |
| pytest DEP002 | FP | Test extra plus default test-directory exclusion; native dev-group setting resolves it. |
| utility_harness.py:21 schemas DEP003 | FP | Repository first-party schema package/packaging surface. |
| scripts/guard_issue_create.py:28 repo_root DEP001 | FP | Script execution fallback imports the sibling repo_root module. |
| scripts/log_gate_ceded.py:25 repo_root DEP001 | FP | Same legitimate sibling-module fallback. |
| scripts/verify_gate.py:51 repo_root DEP001 | FP | Same fallback; no missing PyPI dependency. |

One preliminary run used the deprecated `--pep621-dev-dependency-groups`; the final retained command uses `--optional-dependencies-dev-groups`. No suppressions/configuration were adopted. Dynamic-import blind spots remain a reason to review findings, not remove dependencies automatically.

## Clones: jscpd

```text
npx --yes jscpd@5.4.2 . --reporters json --output $OUT/jscpd-full --no-colors
npx --yes jscpd@5.4.2 . --changed --fail-on-new-clones --baseline $OUT/jscpd-changed-baseline.json --reporters json --output $OUT/jscpd-changed --no-colors
npx --yes jscpd@5.4.2 . --baseline-from-ref 084935b --fail-on-new-clones --reporters json --output $OUT/jscpd-reference --no-colors
npx --yes jscpd@5.4.2 research_swarm scripts tests --format python --workers 1 --reporters json --output $OUT/jscpd-owned --no-colors
npx --yes jscpd@5.4.2 research_swarm scripts tests --format python --workers 1 --baseline-from-ref 084935b --fail-on-new-clones --reporters json --output $OUT/jscpd-owned-reference --no-colors
```

Whole repository: **2270 clones**, 116116 duplicated lines/384142 lines (30.227%), 2206 sources. Native per-format counts are retained; the largest are Markdown=1012, diff=689, Python=298, text=105, YAML=39, JSON=32. They include pinned upstream copies/examples and transformation artifacts. Base-relative mode reports **2283 current clones/119 new**, exit 1. These mode totals differ; do not subtract them to infer new-clone counts. The clean `--changed` run exits 0 and reports zero new clones, storing its baseline only in the ignored report directory.

Owned Python with one worker: **275 clones**, 3801 duplicated/117141 lines (3.245%), 214 sources above scanner thresholds. Both current/base-relative modes agree on the 275 current clones; **4 are new versus 084935b**, exit 1. No semantic/embedding mode, model download, or API was enabled.

Ten manual clone samples (all true text matches; action suitability is distinct):

| Pair | Assessment |
|---|---|
| media_harvest.py:139 / x_harvest.py:372 (new, 6 lines) | Identical JSONL append helper; review candidate, no demonstrated defect. |
| test_issue_184_original_profiles.py:66 / test_issue_270_required_tool_not_used.py:135 (new, 20) | Shared scripted fixture shape; test independence may be intentional. |
| test_media_harvest.py:115 / :148 (new, 13) | Similar separate failure-case fixture setup. |
| test_media_harvest.py:128 / :160 (new, 6) | Corresponding assertions in independent cases. |
| adversarial_verification.py:121 / eval_gate.py:156 (old, 7) | Similar result validation; candidate reuse needs semantic review. |
| agency_agents_catalog.py:108 / legacy_finance_catalog.py:223 (old, 9) | Manifest validation boilerplate across catalog domains. |
| capability_usage.py:632 / :701 (old, 9) | Similar table rendering in separate report paths. |
| CI workflow:19 / release workflow:14 (old, 13) | Intentional pinned checkout/setup steps. |
| agency-agents-orchestrator reference:14 / pinned upstream:14 (new, 17) | Required upstream retention, not accidental product duplication. |
| agency-design-brand-guardian reference:23 / pinned upstream:23 (new, 300) | Another pinned source/reference copy. |

Final disposition: report-only for owned Python and DROP broad vendor-clone blocking. Do not enforce repository-wide new-clone blocking over retained catalogs/tests without ownership and reuse policy; the native baseline is feasible, but not sufficient to establish usefulness.

## Dependency admission and cooldown

`git diff 084935b 0fe0287 -- pyproject.toml uv.lock` was retained. New direct requirements are the merged optional media extra: yt-dlp>=2025.1.15, faster-whisper>=1.1,<2, av>=11,<16. No direct requirements changed in the evaluation tree. There is no checked-in admission allowlist, so “approved” here means declared in the merged project manifest, not a newly invented security approval.

There are **15 new lock entries / 14 distinct packages** (two NumPy variants). Every entry points to `https://pypi.org/simple`, pins an exact lock version and has SHA-256 fields for its available locked artifacts. These are hash-presence/registry checks; media wheels were not downloaded or independently audited. Requirement ranges are not exact pins even though lock versions are exact.

All entries were checked, exceeding the ten-sample requirement. Ages are complete days at 2026-11-02T00:00Z from observed first upload; they are metadata, not a trust score. Full package-first-upload dates/ages, artifact upload ranges and source URLs are retained in `dependency-admission-metadata.json`.

| Package/version | Version age (days) | License |
|---|---:|---|
| av 15.1.0 | 428 | BSD-3-Clause |
| ctranslate2 4.8.4 | 7 | MIT |
| faster-whisper 1.2.1 | 366 | MIT |
| filelock 4.2.4 | 13 | MIT |
| flatbuffers 25.12.19 | 317 | Apache-2.0 |
| fsspec 2026.9.0 | 44 | BSD-3-Clause |
| hf-xet 1.7.1 | 4 | Apache-2.0 |
| huggingface-hub 2.3.0 | 9 | Apache-2.0 |
| numpy 2.4.6 | 167 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| numpy 2.5.4 | 22 | Same compound license |
| onnxruntime 1.31.1 | 6 | MIT |
| protobuf 7.36.2 | 45 | BSD-3-Clause |
| tokenizers 0.23.3 | 23 | [Apache-2.0, pinned tag license](https://raw.githubusercontent.com/huggingface/tokenizers/v0.23.3/LICENSE) |
| tqdm 4.70.1 | 51 | MPL-2.0 AND MIT |
| yt-dlp 2026.10.26 | 6 | Unlicense |

Native resolver comparison copied manifest/lock/README/license into three disposable directories, then ran `uvx --from uv==0.12.6 uv lock --directory DIR --upgrade`, with no cutoff, `--exclude-newer 2026-10-26T00:00:00Z` (7-day scenario), and `--exclude-newer 2026-10-03T00:00:00Z` (30-day scenario). All three exited 0. Compared to the no-cutoff upgrade, **20 package names differ at 7 days, 44 at 30 days**; complete version sets are retained in `resolver-comparison.json`. Examples: yt-dlp 2026.10.26→2026.10.21→2026.8.19; hf-xet 1.8.0→1.7.0→1.6.0; onnxruntime 1.31.1→1.31.0→1.30.0. The existing faster-whisper/av<16 compatibility constraint remains.

This demonstrates an available native filter, not that either duration is an optimal admission policy. Artifact-age filtering, license metadata, pins and hashes do not by themselves establish vulnerability absence, maintainer identity, or complete supply-chain protection. No example admission script was adopted.

## Flake-tool diagnostics

Installed help was retained before trials, confirming native flags for order/seed, reruns, repetition and timeout. No test source, skip, xfail, gate receipt or collection rule changed. See the repository's existing `.grok/agents/cazador-de-flaky.md` and `scripts/guard_tests.py` for the preserved policy/guards; no claim of a repaired flake is made.

- First full diagnostic: all four pinned plugins in an ephemeral `uv run --with` environment; `pytest -vv --randomly-seed=267 --reruns=0 --durations=20 --junitxml=...`. **1 failed, 1381 passed, 12 skipped**, 318.61s. Full order and initial failure retained.
- The sole failing test was `test_mcp_stdio_survives_disconnect_and_reconnects_cross_client`: supervisor launch returned WinError206. Isolated in the same augmented environment with `--reruns=1 --fail-on-flaky`: **1 failed, 1 rerun**, 11.46s, both failures retained. In the unchanged native project environment: **1 passed**, 11.72s. These are environment-sensitive observations, not an established random-order race.
- Read-only native launcher-builder instrumentation measured probe command lengths 23990 vs 24778 characters, both below the Win32 limit for that smaller probe. It did not capture the failing test's actual arguments; do not claim its exact overflow field has been identified.
- The same four pinned plugins were then installed only into this worktree's disposable `.venv` with `uv pip install --python .venv/Scripts/python.exe pytest-randomly==5.0.0 pytest-rerunfailures==16.7 pytest-flakefinder==1.1.0 pytest-timeout==2.4.0`. The isolated test with seed267 and zero reruns passed. The stable-environment full rerun, `uv run --no-sync python -m pytest -vv --randomly-seed=267 --reruns=0 --durations=20 --junitxml=...`, passed **1382 tests, 12 skipped**, exit 0, **327.79s**. Both environments' results remain separate.
- Flakefinder: the existing branch-budget intake test, `--flake-finder --flake-runs=5`: **5 passed**, 3.96s. This tests plugin compatibility/repetition, not the absence of all flakes.
- Timeout: the known passing stdio test at an intentionally tiny 0.001s threshold exited 1 without a useful captured final report. A separate Scripted-only catalog/publication test with `-s --timeout=0.05 --timeout-method=thread` exited 1 and emitted the stack/timeout marker. Windows thread mode can end the process before normal fixture/report cleanup; do not enable an arbitrary blanket threshold.

All observed diagnostic findings were hand-checked (fewer than ten per plugin): randomly/rerunfailures had the one environment-sensitive failure; flakefinder had zero failures; timeout had the two intentionally induced timeout outcomes. First failures/reruns are not converted into success evidence or hidden from counts. One green run is not the repository's 20-run proof for a flake repair.

## Large files and git-sizer

`uvx --from pre-commit-hooks==6.0.0 check-added-large-files --enforce-all <tracked-files>` was run over all **2652 tracked files**. Passing all names in one Windows command failed with WinError206; native CLI batches of 70 paths then covered every tracked name. **One finding**, checked in full: `assets/poster.png`, **1817242 bytes**, exceeds the default 500KiB limit. It is intentionally referenced by README:31; no file was moved, excluded, or rewritten. Whether to keep that presentation asset in Git or distribute a future binary through Releases is an asset policy decision; this 1.73MiB image is not a GitHub hard-limit violation.

Git-sizer ran against the complete, non-shallow local clone, including all refs. JSON and verbose outputs were retained separately. Other maintenance branches advanced during the evaluation, so the first JSON snapshot (417 commits/278 refs) and later verbose snapshot (418/280) are explicitly different all-ref inventories, not claimed as the immutable reference tree's history alone. The one starred concern was maximum relative path length **131 bytes**, checked against the actual catalog transformation-manifest path. It is not evidence of data corruption.

Ten reviewed git-sizer metrics (verbose snapshot): commits=418; maximum commit=2504 bytes; trees≈2.17k; maximum tree entries=259; blobs≈3.75k/92.2MiB; largest blob=1817242 bytes (poster); refs=280; maximum history depth=307; maximum path depth=7; maximum path length=131 bytes (one star). These are accurate inventory/shape observations, not ten defects. The largest ten tracked files are retained in `tracked-file-sizes.json`; no history cleanup or upload ran.

## Local-hook bypass trials

Only a disposable nested repository received `pre-commit install`; the product repository's hooks/configuration were not changed. A local system-language sentinel (`python -c "import sys; sys.exit(1)"`) deliberately rejected commits. All six trials were inspected (fewer than ten):

| Trial | Exit | Observation |
|---|---:|---|
| Normal empty commit | 1 | Sentinel blocks it. |
| `git commit --no-verify` | 0 | Missed by local hook. |
| `git -c core.hooksPath=empty-hooks commit` | 0 | Missed by local hook. |
| `SKIP=evaluation-sentinel git commit` | 0 | Hook-manager skip accepted. |
| `git commit-tree` | 0 | Creates a commit object without the commit hook. |
| `PRE_COMMIT_ALLOW_NO_CONFIG=1`, config still present | 1 | Negative control: it does not skip an existing configuration. |

Native hooks are useful feedback, not prevention against an actor controlling Git commands/configuration. This does not evaluate a newly implemented command interceptor; none was built. The observed bypasses motivate independent CI/range checks, rather than a claim that local hooks cannot be skipped.

Explicit coverage limit: no tracked command-interception mechanism specifically preventing these bypasses was found. The trial measures native hooks and manager skipping. External desktop/global-agent interception coverage was not established; no custom interceptor was implemented to fill that gap.

## Generated/vendor attributes and archive trial

The live `.gitattributes` only preserves exact catalog/schema bytes with `-text`; current native `git check-attr` output was retained. A disposable trial tree tested vendor flags on pinned upstream/reference copies, generated flags on candidate snapshots/manifests/adaptation diffs, documentation flags on docs, and synthetic `export-ignore`/`export-subst` controls. No live `.gitattributes` change occurred.

Ten actual source samples were copied into that disposable tree and manually classified:

| Sample | Trial mapping / assessment |
|---|---|
| catalogs/.../sources/upstream/academic/academic-anthropologist.md | Vendored source bytes; retain provenance/review access. |
| catalogs/.../bundles/agency-academic-anthropologist/references/upstream-agent.md | Vendored retained reference. |
| catalogs/.../profiles/agency-academic-anthropologist/snapshot.json | Candidate generated mapping; regeneration must remain independently verifiable. |
| same profile/transformation-manifest.v1.json | Candidate generated mapping; does not authorize hiding provenance edits. |
| same bundle/adaptation.diff | Candidate generated mapping; retain the reviewable adaptation itself. |
| schemas/shared-research-contract.v1.2.0.schema.json | Keep byte pin and review visibility; not labeled generated. |
| docs/operating-model.md | Documentation; handwritten policy remains reviewable. |
| research_swarm/controller.py | Product source; no generated/vendor flag. |
| tests/fixtures/issue126_archived_payload.json | Retained regression evidence; no automatic diff hiding. |
| assets/poster.png | Authored presentation asset; no generated/vendor flag. |

Native `git check-attr --all -- <paths>` confirmed those trial mappings. Native `git archive HEAD --format=zip` retained **all ten source samples byte-for-byte**; the synthetic ignored file was absent and the synthetic revision placeholder expanded. This demonstrates attribute/archive behavior, not reproducible regeneration of every generated candidate. Do not label broad source directories generated merely to hide diffs, or exclude tests/gates from an archive to avoid review. No actual product/source archive distribution changed.

## Gitleaks

```text
gitleaks git --log-opts="--all" --redact=100 --no-banner --no-color --report-format json --report-path $OUT/gitleaks-all-refs.json
gitleaks git --log-opts="084935b..0fe0287" --redact=100 --no-banner --no-color --report-format json --report-path $OUT/gitleaks-changed-range.json
gitleaks git --staged --redact=100 --no-banner --no-color --report-format json --report-path $OUT/gitleaks-staged.json
```

All-ref scan: **236 non-merge commits, approximately 21.70MB scanned, 0 findings**, exit 0. The requested base-to-reference range: **8 commits, approximately 226.51KB, 0 findings**, exit 0. Clean staged check: zero findings, exit 0. Thus all findings were inspected: zero, rather than invented ten samples. A clean regex scan is not a guarantee against all secrets. The final disposition is report-only. In particular, staged scanned 0 bytes and no positive Gitleaks control was executed. This proves only an empty staged check and a clean inventory under the invoked scans, not the effectiveness of any future hook. No hook/workflow was installed here.

## Limits and retained evidence

- Tool findings were evaluated, not repaired. No adoption/change to AGENTS, Git hooks, project dependencies, archives, or source occurred.
- Manual samples are small, purposive and labeled; no statistical false-positive rate or automatic deletion/refactor authorization is inferred.
- Import contracts are candidates, not an approved layering specification. Optional dependency environments and dynamic Python surfaces matter to types/dead-code/dependency tools.
- Cooldown comparisons are resolver-only. They do not execute new dependencies or prove binary/behavior compatibility. Licenses are observed metadata/source licenses, not a legal approval.
- Full-repository clone modes and all-ref repository-size snapshots have explicit scope differences. They must not be compared as controlled source-only measurements.
- The retained original evaluation includes complete native reports, full pytest traces/JUnit and baselines. This published directory includes only the normalized selection and explicit excerpts listed in README.md; omitted bytes remain inventory/hash references, not published evidence files.

Final verification: stable-environment randomized suite **1382 passed / 12 skipped**, no reruns; `git diff --exit-code` clean and `git status --short` empty. The evaluation branch still points to the reference commit. The original temporary-environment failure remains retained and reported.

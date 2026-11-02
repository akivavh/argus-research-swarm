# Static-check evaluation evidence — 2026-11-02

This directory is a durable, normalized selection from the report-only evaluation of issue #267. Start with [evaluation.md](evaluation.md). It is documentation and retained experiment data, not installed lint/type/import/hook configuration.

The final evaluation dispositions are **report-only** for Ruff lint/style/complexity, basedpyright standard mode and the explored native baseline, import graphs/trial contracts, Vulture, calibrated deptry, owned-Python jscpd, uv cooldown, size diagnostics, flake plugins, attributes and Gitleaks. **DROP** deadcode as a default gate and broad vendor-clone blocking. These dispositions follow native experiments and inspected false positives; external documentation/package metadata are orientation. No gate installation is required to complete this evaluation, and adoption/enforcement remain separate work.

## Reference and scope

The measured checkout was `0fe028771ad83698fce3722eb71c245bf7928ad0`, with 218 owned Python files. Later main `5d6e8b593d6fa2801f7e6563256a9d56e098778e`, after PR #294, has 226; four modules and nine test files changed. [reference-context.json](reference-context.json) records the native Git inventory. These historical counts are **not a current enforcement baseline**.

Manual samples are purposive case reviews, with TP/FP/unknown labels; they are not statistical population estimates. Each tool has ten inspected cases, or all findings when fewer than ten existed. Structural metric violations are not automatically correctness defects or permission to refactor/delete code.

Gitleaks staged scanned **zero bytes**, and the evaluation ran **no positive Gitleaks control**. Its clean outputs establish only an empty staged check and a clean inventory under those scans. They do not demonstrate the effectiveness of a future hook. Native Git/pre-commit bypasses were exercised; external desktop/global-agent interception coverage was not established.

## What is published

| Evidence | Contents |
|---|---|
| `counts.json` | Complete retained per-rule counts, including all 47 basedpyright recommended diagnostic categories and standard/baselined summaries |
| `native-summaries.json` | Complete native clone statistics by format/mode and the two full-suite JUnit count summaries, with source hashes; full fragments/logs remain omitted |
| `tool-metadata.json`, `dependency-admission-metadata.json` | Version, source/license and release/upload metadata; package/version ages and locked artifact hash presence |
| `resolver-comparison.json` | Complete version-set differences for the no-cutoff/7-day/30-day native resolver trials |
| `dead-code-overlap.json`, native Vulture/deadcode outputs | The 92 exact overlaps and original findings/compatibility failure |
| `import-graph.json`, `import-contracts.ini`, `import-contracts.txt` | Real 62-module/225-edge graph, explicitly trial contracts and native results |
| `format-manual-samples.json` | The ten reviewed formatter cases and additional in-memory AST comparisons |
| `type-trial/` | Small standard-mode fixture, native example configuration, one-error baseline and existing/new-error outputs |
| `basedpyright-baselined.json` | The full recommended-mode baseline check summary; the 19,309-entry project baseline itself is intentionally omitted |
| deptry, clone, Gitleaks and exit-status outputs | Small native results supporting the report; no adoption configuration |
| pytest outputs | Isolated native/augmented/stable runs, timeout/repetition diagnostics, and explicitly marked excerpts from the two full suite logs |
| hook/attribute examples and outputs | Disposable trial inputs/results; no hook or attribute configuration active in the product |

No multi-megabyte baseline, binary tool, poster image, complete ZIP archive or full retained run archive is included. The source worktree and its original outputs were left unchanged.

## Provenance and hashes

- [original-sha256.json](original-sha256.json) records original byte lengths and SHA-256 values for the 63 selected retained inputs, keyed relative to the original evaluation output directory.
- [normalized-sha256.json](normalized-sha256.json) records the 63 published normalized copies/excerpts. It deliberately excludes newly authored package metadata/this README/reference context/native summaries; the Git commit retains those files. Native summary projections also identify and verify their original source hashes against the raw inventory.
- [provenance.json](provenance.json) maps each published file to its retained source and declares transformations. The report additionally records the final evaluation dispositions and reference/staged-scan limits. The two full pytest logs are explicit first-18/last-24-line excerpts, not complete logs.
- [raw-output-index.json](raw-output-index.json) preserves the **132-entry original raw inventory and hashes**. It is not a manifest of this directory and does **not** promise publication of all indexed bytes. Its original report hash names the retained original report, while the normalized report has its own digest above.

Text/JSON copies use UTF-8/LF. Local checkout paths become `${SOURCE_ROOT}` and original output paths become `${EVALUATION_ROOT}`. External tool-cache/runtime/temporary paths use descriptive suffixes under `${EVALUATION_ROOT}`. Public source URLs, diagnostic contents, counts, native exit observations and original hash values remain intact. The standard-mode example's old checkout-relative includes are expressed as `${SOURCE_ROOT}` placeholders. The Import Linter text output additionally has trailing whitespace/surplus final blank lines trimmed; this transformation is declared in provenance.

The complete original raw inventory and its original hashes were independently checked before publication. A normalized copy is not byte-identical to its source; the two hash sets must not be substituted for one another.

## Reproduction

Use a disposable checkout of the measured reference, install the project with `uv sync --locked --extra test`, and run the pinned commands in the report with a separate output directory. Tool metadata and report commands record versions/settings. Current main has changed, so a fresh scan of current main is a new measurement, not a reproduction of these counts.

Example configurations are inert: Python fixture sources have `.py.txt` extensions, and active configuration filenames have `.example` suffixes. To repeat the small type-baseline experiment, copy `before.py.txt`/`after.py.txt` to `before.py`/`after.py` in a disposable directory and copy `pyrightconfig.json.example` there as `pyrightconfig.json`. From that disposable directory:

```text
uvx --from basedpyright==1.40.2 basedpyright --project pyrightconfig.json before.py --writebaseline --baselinefile fresh-baseline.json
uvx --from basedpyright==1.40.2 basedpyright --project pyrightconfig.json before.py --baselinefile fresh-baseline.json --outputjson
uvx --from basedpyright==1.40.2 basedpyright --project pyrightconfig.json before.py after.py --baselinefile fresh-baseline.json --outputjson
```

The second command should analyze one file with no remaining errors; the third should analyze two files and retain the new assignment error. The small retained fixture baseline is evidence of this mechanism, **not a project baseline**. The full recommended-mode baseline exploration and the standard-mode project report are separate measurements.

For hook/archive reproduction, copy the `.example` files to their native configuration names only inside fresh disposable repositories and use the trial commands/ten source paths recorded in the report. The sentinel deliberately fails. Attribute flags and archive controls were never installed into the product. The native archive trial preserved all ten source samples byte-for-byte; its small result record is published, while the complete ZIP is only indexed.

Normalized hashes identify the UTF-8/LF publication bytes stored in Git. An LF checkout can use native `sha256sum` or PowerShell `Get-FileHash -Algorithm SHA256`; an autocrlf-converted Windows working copy must first normalize line endings or hash the Git blob bytes instead. This package does not change the repository's line-ending policy. For large JSON evidence, query selected fields rather than printing whole files.

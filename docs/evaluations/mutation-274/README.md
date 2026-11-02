# Bounded mutation evaluation

Refs #274. Windows 11, CPython 3.14.7, source revision
`c672f3039c14a65860e88d61c71f34e886a48b79`.

The new contract/property tests detect 13 additional **mutant variants** against
the frozen selection of 36 existing tests. They do not represent 13 independent
defects: two operators invert the same member-allow condition, and three variants
change the zero fallback on different budget axes. No production code changed.

| Outcome | Existing tests, run A | Unchanged run B | Existing plus new tests |
| --- | ---: | ---: | ---: |
| Selected native variants | 169 | 169 | 169 |
| Behavioral variants detected | 58 | 58 | 71 |
| Surviving variants | 101 | 101 | 88 |
| Compiler-invalid variants | 10 | 10 | 10 |
| Timeouts / infrastructure errors | 0 / 0 | 0 / 0 | 0 / 0 |
| Outside-scope mutation jobs | 592 | 592 | 592 |

All 88 final survivors change annotations. Their function instructions,
constants, names, argument layout and exception tables are identical under
compilation of the frozen source. This equivalence is limited to validator and
permission-call behavior; it excludes type-annotation introspection and source
debug-position metadata. The surviving differences are retained, not counted as
kills. Every survivor has an individual disposition in [after.json](after.json)
and a corresponding proof record in
[annotation-equivalence.json](annotation-equivalence.json).

The behavioral score denominator is therefore **71 = 169 - 88 - 10**:
58/71 before and 71/71 after. This denominator is specific to this scope and
adjudication. Cosmic Ray's native `KILLED` counts are 68 and 81 because it also
labels ten syntactically invalid programs as killed. Those jobs have empty
stdout: the native runner discards child stderr. A separate compile check of
every selected native mutation identifies them in
[invalid-mutants.json](invalid-mutants.json); they receive no behavioral credit.

## Scope and controls

The scope is four pure functions, with all native operators retained:

| Module | Functions | Inclusive frozen line ranges |
| --- | --- | --- |
| `research_swarm/tool_policy.py` | `normalize_tool_policy`, `resolve_allowed_native_tools` | 101-128, 157-178 |
| `research_swarm/intake.py` | `normalize_branch_budget`, `effective_branch_budget` | 276-305, 308-321 |

Cosmic Ray generated 761 jobs across the two modules. Its **native
`cr-filter-lines`** excluded 592 jobs outside these ranges. Excluding mutation
jobs does not skip or remove repository tests. No source pragma, test assertion,
gate, hook or governing instruction was weakened or edited for this evaluation.

The seven-test qualification pass is retained in [preflight.json](preflight.json).
It is not the improvement baseline. Inspection found an existing NONE-contract
control outside that selection, so the baseline was widened to all 36 tests in
the five relevant files before properties were added. Those existing controls
detect 13 more variants than the qualification selection; the new tests receive
no credit for that difference.

The exact 36-test commands are in the two `*.baseline.toml` files. Run A's
complete inventory is [baseline-A.json](baseline-A.json). Run B uses the same
configuration, sources and selected tests; all 169 selected outcomes and all
592 outside-scope outcomes match by mutation specification.
[baseline-stability.json](baseline-stability.json) records this comparison.
Two matching runs are a limited stability check, not a claim to have repaired a
flaky test or proved that the whole suite is free of flakiness.

The parent task's full-suite baseline at the same source revision and locked
CPython 3.14.7 environment was **1437 passed, 12 existing skips**. That result is
reused as an antecedent, rather than described as a new run in this worktree.
Mutation executions use the explicitly selected tests, not the entire suite.
Other existing tests outside that selection could also detect a variant; this
evaluation does not claim all 13 escaped every original repository test.

## Added oracles and fault witnesses

[The new test file](../../../tests/test_issue_274_validator_properties.py) contains
21 collected cases. It executes the real validators and permission resolver,
without mocking their logic. Constants come from the request contract: three
native tool names, contract-specific tools, deny precedence, member narrowing,
and three budget axes whose missing values default to zero while null remains
unbounded. Cases cover valid and malformed tool lists/member layers, unsupported
shapes, booleans and negative budgets, supported keyword calls, and conservative
fallbacks. Hypothesis is pinned by `uv.lock` to 6.170.14; deterministic settings
and explicit boundary examples retain reproducibility without a mutable example
database. No pre-existing test assertion changed.

The original implementation passed the new 21 cases and the combined 57-test
selection. Each of the 13 previously surviving runtime variants then failed a
new test on the identical native mutation scope. The exact failing nodes,
native diffs and failure output are recorded per variant in
[after.json](after.json), including reproducible Hypothesis examples or explicit
parameter cases. The final 88 survivors all have the annotation disposition;
there are no unresolved runtime survivors in this selected experiment.

Full-suite verification after the change: **1458 passed, 12 existing skips**
in 339.36 seconds. The explicit `uv run python scripts/verify_gate.py` completed
with exit 0 and a fresh receipt containing `passed=true`, `collected=1470`.
[validation.json](validation.json) records the read-back, environment and final
test/configuration hashes. Production diffs and all pre-existing test diffs are
empty.

## Tool comparison and reproducibility

The existing repository had pytest and issue regressions, but no mutation or
property-testing dependency/configuration. Two maintained public candidates
were examined through official documentation, registry metadata and installed
tool behavior:

- **Cosmic Ray 8.7.0, MIT:** native local distributor and native line-range
  filter worked on this Windows/Python environment. The website's filter page
  omits `cr-filter-lines`, but the installed release exposes it and its native
  implementation was inspected. Only this bounded syntax surface is tested;
  this is not a compatibility claim for every Python 3.14 feature.
- **mutmut 3.8.1, BSD-3-Clause:** its current documentation requires `fork` and
  WSL on Windows. No WSL installation or second execution environment was added
  when the native Cosmic Ray path already met the scope requirement.

[toolchain.json](toolchain.json) retains registry metadata and official URLs;
external URLs remain orientation leads until retained through the repository's
swarm-backed research path. Hypothesis (MPL-2.0) and sortedcontainers 2.4.0 are
test-extra dependencies only. Cosmic Ray is an isolated experiment tool and is
not added to the project runtime, test extra, CI or hooks.

For the original baseline, use a disposable checkout of the frozen revision and
its locked test extra. Copy this directory's configurations into that checkout.
For the follow-up, use the evaluation commit with its locked test extra:

```powershell
uv sync --locked --extra test --python 3.14.7
uvx --from cosmic-ray==8.7.0 --with-requirements docs/evaluations/mutation-274/mutator-requirements.txt cosmic-ray init docs/evaluations/mutation-274/tool_policy.baseline.toml .pytest_tmp/issue-274/tool_policy.baseline.sqlite
uvx --from cosmic-ray==8.7.0 --with-requirements docs/evaluations/mutation-274/mutator-requirements.txt cr-filter-lines --config docs/evaluations/mutation-274/tool_policy.baseline.toml .pytest_tmp/issue-274/tool_policy.baseline.sqlite
uvx --from cosmic-ray==8.7.0 --with-requirements docs/evaluations/mutation-274/mutator-requirements.txt cosmic-ray baseline docs/evaluations/mutation-274/tool_policy.baseline.toml
uvx --from cosmic-ray==8.7.0 --with-requirements docs/evaluations/mutation-274/mutator-requirements.txt cosmic-ray exec docs/evaluations/mutation-274/tool_policy.baseline.toml .pytest_tmp/issue-274/tool_policy.baseline.sqlite
```

Create the `.pytest_tmp/issue-274` directory first. Repeat with `intake` for the
second module. Initialize a separate session for the unchanged repetition; use
the `*.after.toml` files and another session for the follow-up. Never initialize
over a completed database. The pinned isolated tool environment is in
[mutator-requirements.txt](mutator-requirements.txt). The configured test command
uses Windows's `.venv/Scripts/python.exe`; other platforms were not measured.

Native mutation tests disable bytecode writes. The configuration also uses an
isolated bytecode prefix, so existing target bytecode cannot hide a mutation.
Dependencies were warmed with an unmutated selected-test run, and only the two
target-module bytecode files were then removed after checking they lay inside
that prefix. No test source or test result was deleted. Native session SQLite
files and raw logs remain in the ignored `.pytest_tmp/issue-274` directory;
portable sanitized inventories, diffs, outcomes, failure evidence and tool pins
are retained here. JSON artifacts should be queried by selected fields rather
than dumped in full.

## Interruption, cost and recommendation

A human-requested pause interrupted one intake mutation during the follow-up.
The transient source change was restored and original byte hashes were checked
before resuming. The existing SQLite sessions retained 83 completed tool-policy
jobs and 36 completed intake jobs; native `exec` ran only the 50 remaining intake
jobs. Comparison with the pause backup proves the earlier completed results
were unchanged and exactly those 50 pending job IDs gained results.
[interruption.json](interruption.json) records the boundary. An interrupted job
was never counted as green, and no new campaign or configuration was substituted.

Measured command wall times: qualification **758.04 s**; unchanged baseline A
**878.88 s**, B **875.95 s**; follow-up resume **327.06 s**. The interrupted first
portion of the follow-up has no completed stopwatch receipt, so its active time
and the total follow-up time are **unavailable**, not zero. Pause time is not
charged to test execution. Setup/reporting time is outside these command timers.
No external model/provider was called for this experiment; agent token and money
figures were not exposed and are not inferred. The runs shared a normal working
machine, rather than a controlled performance benchmark.

**Recommendation:** retain the property tests and use mutation analysis locally
on similarly bounded pure surfaces when a concrete question justifies it.
Do not introduce a score gate, a CI threshold or a repository-wide mutation run
from these results. The useful evidence is the independently justified failing
oracles and survivor dispositions; a higher mutation score alone does not show
that the tests catch the repository's real future bugs.

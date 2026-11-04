# File-size ratchet evaluation

Refs #265. **Decision: reject the proposed global blocking ratchet.** Retain
file sizes as diagnostics for deliberate architecture work, including the
module-separation plan in #273. This evaluation does not install a hook, add a
size rule, change agent instructions or split a module.

The acceptance criterion is a reproducible size inventory, an honest assessment
of observed editing friction, and a decision that weighs existing mechanisms,
the arbitrary threshold and the risk of mechanical splits.

## Measured repository surface

The fixed reference is `0fe028771ad83698fce3722eb71c245bf7928ad0`, also used by
the static-check evaluation in PR #295. Native `git ls-tree -r -l` reports
**218 Python files: 62 runtime modules, 24 scripts and 132 tests**. Of these,
**52 exceed 20,000 bytes** and **8 exceed 100,000 bytes**. The complete paths,
Git blob IDs and byte lengths are retained in [size-inventory.json](size-inventory.json).

| Core module | Git blob bytes | Approximate tokens, bytes / 4 |
| --- | ---: | ---: |
| `research_swarm/controller.py` | 303,688 | 75,922 |
| `research_swarm/provider.py` | 298,091 | 74,522.75 |
| `research_swarm/service.py` | 219,563 | 54,890.75 |
| `research_swarm/catalog.py` | 207,951 | 51,987.75 |
| `research_swarm/live_campaign.py` | 152,896 | 38,224 |

These are Git blob sizes, independent of Windows checkout line-ending
conversion. Bytes divided by four is the proposal's heuristic, not a model
tokenizer measurement. The issue's earlier 204-code-file denominator and this
218-Python-file denominator are different snapshots/scopes; their percentages
must not be interpreted as a growth experiment. Later main
`5d6e8b593d6fa2801f7e6563256a9d56e098778e` has 226 Python files and changes four
runtime modules and nine tests. The retained inventory is a historical
measurement, not a current enforcement baseline.

Reproduce the inventory from any checkout retaining that commit:

```text
git ls-tree -r -l 0fe028771ad83698fce3722eb71c245bf7928ad0 -- research_swarm scripts tests
```

Select `.py` paths, interpret the fourth metadata field as bytes, and compare
strictly greater than 20,000 or 100,000. Do not read working-tree file sizes or
round approximate tokens before applying the byte threshold.

## What the session observation establishes

[friction.json](friction.json) retains a bounded, previously completed native
observation from 2026-11-02, recovered without rerunning or widening its sample.
It queried **11 session files, 27,784,068 bytes**. It is a convenience sample of
that day's available project subagent sessions, including retrospective code
review packets. It excludes the older main-session file and earlier sessions.

| Module | Explicit read calls | Range/prefix calls | Subsequent reads in the same chat | Patch calls |
| --- | ---: | ---: | ---: | ---: |
| controller | 35 | 34 | 28 | 8 |
| provider | 28 | 23 | 23 | 7 |
| service | 33 | 32 | 26 | 4 |
| catalog | 21 | 20 | 17 | 2 |

The literal classifier returned no counts for `live_campaign`; that is missing
coverage, not evidence of zero friction. Read categories overlap. Variable-held
paths, searches, other tools and attribution inside chained commands are not
exhaustively recognized. The observation does not establish failed-patch or
size-rejection counts; missing fields are not zeros.

Partial reads are required by repository policy. Subsequent reads may be normal
inspection or an independent review. Neither count establishes wasted effort,
a failed edit, a causal relation to file size or a benefit from splitting.
There is no comparable before/after group, representative population sample,
or calibrated threshold. Earlier Claude observations in the issue likewise
reported no measured size rejection; they are not Codex measurements.

## Existing mechanisms and alternatives

The repository already has bounded-read instructions, regression tests and the
full-suite verification contract. Its architecture plan (#273) names candidate
boundaries. The static evaluation (#267, PR #295) explores report-only
complexity/function-size checks, import graphs and manual review. These are
useful inputs for selecting a cohesive extraction; they do not prove that every
large file should be divided or that a global threshold is calibrated.

| Alternative | Reuse and concrete gap | Disposition |
| --- | --- | --- |
| Native Git inventory and a deliberate extraction plan | Already available; identifies hotspots without forcing an unrelated edit to split a module. Does not automatically prevent growth. | Retain |
| Absolute 5,000-token pre-commit limit | Would reject every changed legacy file above the limit, even an essential correction. No measured threshold benefit offsets that disruption. | Reject |
| New-file limit plus no-growth legacy ratchet | Avoids rejecting shrinkage, but still blocks small necessary additions and can encourage arbitrary sibling modules. Neither causality nor a suitable limit was established. | Reject as a default |
| Existing public size checker | Reuse before building an adapter if a future, separately justified trial needs checks. Index-byte semantics and token-ratchet support must be verified. | Orientation only; not installed |
| New custom size-hook implementation | Adds installation, worktree, bypass, index and maintenance obligations while the underlying policy remains unjustified. | Do not build |

The maintained public implementation examined was
[loq at `b20f9da`](https://github.com/jakekaplan/loq/tree/b20f9da53d771af3e3a767b64c2d6f25e1bd4c75),
version 0.2.0, MIT. Its [README](https://github.com/jakekaplan/loq/blob/b20f9da53d771af3e3a767b64c2d6f25e1bd4c75/README.md)
documents line and approximate-token checks, exclusions, guidance and legacy
baseline/relax/tighten operations; the latter manage line limits and leave
token-governed files alone. Inspection of its
[Git input selection](https://github.com/jakekaplan/loq/blob/b20f9da53d771af3e3a767b64c2d6f25e1bd4c75/crates/loq_cli/src/check/input_scope.rs#L112)
and [file inspection](https://github.com/jakekaplan/loq/blob/b20f9da53d771af3e3a767b64c2d6f25e1bd4c75/crates/loq_fs/src/inspection.rs#L26)
shows that staged mode obtains changed path names, then inspects working-tree
files. Partial staging can therefore make inspected bytes differ from the index.
This is source inspection, not an executed CLI reproduction or an assertion
about every release. No Windows binary compatibility trial was performed here.
External URLs remain orientation leads pending retention through the project's
swarm research path; they do not support adopting or enforcing a tool. The
rejection rests on the local evidence and missing policy justification.

Native Git exposes staged blobs independently of working-tree files, but using
that capability in a new hook would still be a custom implementation. A future
trial would have to prove new/legacy/shrinking files, partial staging, renames,
binary/deleted paths, exclusions and worktree installation before claiming
index coverage. No adapter is justified by this evaluation.

## Decision and follow-up boundary

The strongest argument for a ratchet is preventing further concentration of
new behavior in existing core modules. The measurements confirm those hotspots.
They do not establish that 20,000 bytes is the right boundary or that blocking
growth produces cohesive modules. A size ceiling can also create many files
without reducing coupling, and splitting under an unrelated repair makes that
repair harder to review.

Choose the existing architecture plan and task-specific extraction review.
There is no new enforcement threshold, exemption list, escape hatch or blocked
agent workflow to configure because adoption was rejected. The issue's
two-week rejection/false-positive/split-quality follow-up is conditional on
adoption; it is not a prerequisite for rejecting this policy.

Revisit only with concrete size-attributable failed edits/reads or review
defects, a justified candidate threshold and a bounded comparison showing that
the intervention improves the actual task without mechanical fragmentation.
That would be a new evaluation, not an autonomous monitoring loop. No provider
calls or model cost measurements were required for this offline decision.

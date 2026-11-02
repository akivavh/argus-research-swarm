# Contributing to Argus Research Swarm

Argus is a source-first research runtime. Contributions are welcome when they
preserve its central contract:

1. Every material claim binds a retained source.
2. Honest absence is better than invented certainty.

That applies to code, documentation, bug reports, and tests. If something was
not verified, describe the gap instead of presenting an inference as fact.

Agents working in this repository are expected to follow [AGENTS.md](AGENTS.md).

The self-improvement loop (`research-swarm loop`) and its offline/live metric
gate are documented in
[docs/operating-model.md](docs/operating-model.md#self-improvement-loop).

## Set up the repository

You need Python 3.11–3.14 and
[`uv`](https://docs.astral.sh/uv/getting-started/installation/). From a clone of
your fork:

```bash
uv sync --extra test
```

This creates the project environment and installs the test dependency declared
in `pyproject.toml`. The lockfile is committed; do not hand-edit it.

## Run the tests

The complete suite is:

```bash
uv run pytest -q
```

That is the exact command `.github/workflows/ci.yml` runs on `ubuntu-latest`
and `windows-latest`; run it as written rather than substituting
`python -m pytest`, so a local result means what a CI result means. It works
from the bare `pytest` entry point because `[tool.pytest.ini_options]` in
`pyproject.toml` sets `pythonpath = ["."]`. Without that setting the editable
install leaves the checkout behind `site-packages` on `sys.path`, and an older
`scripts` package left in site-packages shadows unpackaged checkout helpers.
Do not remove that setting. The frozen contract itself is imported from
`research_swarm`, not from a top-level `scripts` package.

The repository currently collects 1054 tests. Skip counts differ by platform
because some tests guard
on symlink creation, on Windows junctions, and on case-sensitive paths. A local
Windows run without symlink privilege skips more than the runner does. Focused pytest
invocations are useful while developing, but they are not a substitute for the
complete suite: every pull request must pass `uv run pytest -q` before review
and in CI. Run it after your final edit, including documentation or workflow
changes.

When behavior changes, add or update a test that demonstrates the observable
contract. Keep fixtures offline and deterministic; live provider spend is not a
test prerequisite.

## Prepare a pull request

- Keep the change focused and explain the user-visible outcome.
- State what you verified and include the exact test command and result.
- Call out unresolved gaps or platform-specific behavior explicitly.
- Do not weaken worker isolation, provenance checks, or fail-closed behavior to
  make a test pass.
- Do not commit run archives, credentials, authorization tokens, or private
  source material.

## Report a bug or failed run

Agents consuming Argus from outside this repository must report failures and
unexpected behavior, even in COMPLETED runs, using the [issue templates](.github/ISSUE_TEMPLATE/)
and `final/issue-packet.md` when present. Do not repair Argus code/configuration
or alter sealed artifacts from the consuming project. You may fix your own client;
state the changes and uncertainty in the report. Publication requires authorized,
redacted details; security reports follow [SECURITY.md](SECURITY.md). Agents
assigned to maintain Argus inside this repository continue its maintainer workflow.

For a terminal run with failed branches, use the
[failed-run template](.github/ISSUE_TEMPLATE/failed_run.md). Include its
`run_id`, the codes from `failed_branches`, and attach
`final/issue-packet.md`. That packet already contains branch identities, a
reproduction command, and links to the relevant remediation notes.

Before filing, read [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md). It lists
each known engine error, its cause, and whether the run can be reprocessed
without another provider call. For pre-launch questions (mode, roster,
qualification state), read [docs/operating-model.md](docs/operating-model.md)
first rather than reconstructing the answers from `controller.py`. Do not paste
the complete `final/controller-result.v1.json`; it can be several megabytes.
The templates show how to extract only the relevant fields.

The templates bind the GitHub web UI. Issues opened with `gh issue create`
are checked locally by `scripts/guard_issue_create.py`: a `type/bug` or
`type/feature` label, and a body that answers the matching template's
questions.

Use the general
[bug-report template](.github/ISSUE_TEMPLATE/bug_report.md) for incorrect
behavior that did not produce a terminal failed run. Security vulnerabilities
must be reported privately as described in [SECURITY.md](SECURITY.md), never in
a public issue.

## Documentation and evidence

The operator-facing model (what to choose before `start_research`) lives in
[docs/operating-model.md](docs/operating-model.md). Post-run error codes live in
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

Documentation should distinguish observed behavior, project policy, inference,
and unknowns. Link claims about the runtime to the relevant command, test,
artifact, or documentation section. External factual claims should point to a
primary source when one is available. If the evidence does not settle the
claim, preserve that absence plainly.

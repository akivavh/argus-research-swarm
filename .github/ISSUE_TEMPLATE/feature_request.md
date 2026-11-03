---
name: Feature request
about: Propose a focused improvement to the research runtime
title: "[feature] <outcome>"
labels: type/feature
---

## Problem

What research outcome is difficult or impossible today? Include a concrete use
case rather than only a proposed implementation.

## Proposed outcome

Describe the observable result you want. If you have an implementation in mind,
explain it separately so alternatives remain possible.

## Existing path and gap

What current Argus command, MCP tool, artifact, or native dependency mechanism
did you try? Why is it insufficient?

Inventory relevant Argus code, prior decisions, sealed artifacts and validators.
Compare native provider mechanisms, official documentation and maintained public
implementations for this exact problem. Cite evidence; record compatibility,
maintenance/license constraints, what can be reused and the remaining gap.
If not yet investigated, mark it pending rather than claiming nothing exists.

## Source-first and security impact

How should claims remain bound to retained sources? Note any effect on worker
isolation, local-file access, provider spend authorization, or fail-closed
behavior. Unknowns are welcome; identify them rather than guessing.

## Acceptance criteria

For any proposed research run, name the Argus issue decision it will inform,
the unresolved question, expected evidence, per-run roles/focus, marginal value
and estimated spend. Use an issue-relevant topic; preserve comparable inputs for
any before/after claim. Prefer existing evidence or offline replay when enough.
Include a falsification/stop condition; a useful result can be reuse or no build.

- <!-- First measurable condition -->
- <!-- Second measurable condition -->

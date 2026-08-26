---
name: Bug report
about: Report incorrect behavior that is not a terminal failed run
title: "[bug] <short symptom>"
labels: type/bug
---

> If the run ended with failed branches, use the dedicated
> [failed-run template](failed_run.md) instead.

## Environment

- **Argus version/commit**: (`git rev-parse --short HEAD`)
- **Python version**:
- **Operating system**:
- **Client**: CLI | MCP (Claude Code, Codex, Cursor, other)

## What happened

Describe the observed behavior. Bind conclusions to a small log excerpt,
artifact name, or reproducible output where possible. Do not paste credentials,
private source content, or multi-megabyte JSON artifacts.

## Reproduction

Minimal command or MCP call:

```text
<command or request, with secrets removed>
```

## Expected behavior

What should have happened, and what source, contract, or documented behavior
supports that expectation?

## Additional context

If an error code was emitted, check
[docs/TROUBLESHOOTING.md](../../docs/TROUBLESHOOTING.md) first and include only
the relevant code and fields here.

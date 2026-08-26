---
name: Bug report
about: Report a failed or misbehaving run
title: "[run] <error code or short symptom>"
labels: bug
---

## Run

- **run_id**: `rs_...`
- **mode**: AUTO | SINGLE | BATCHES | PANEL
- **version**: commit hash of the engine (`git rev-parse --short HEAD`)

## Receipt (from `final/run-receipt.v1.json`)

- **state**:
- **contract_emitted**:

## Failure (from `final/controller-result.v1.json`)

> Do NOT paste the whole file (it can be several MB). Extract only the fields:
> `python -c "import json;d=json.load(open('final/controller-result.v1.json'));print(d.get('error'));print([f.get('code') for f in d.get('failed_branches') or []])"`

- **error**:
- **failed_branches codes**:

## Before filing, check docs/TROUBLESHOOTING.md

Every known error code is documented there with its cause and fix — including
which failures are recoverable by reprocessing the run **without paying for a
new one**.

## Reproduction

Command or MCP call that launched the run:

```
```

## Expected vs actual

-

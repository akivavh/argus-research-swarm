# Research method adapted from agency-agents

This file is a reusable research METHOD, not a persona and not a roster.
Do not invent teammates, write files, install tools, or take account actions.
Social and community posts are discovery signals, never sufficient authority
for a claim about the world. Trace signal → lead → primary official document,
paper, repository, or dataset. If a public trail exists, start with XSearch,
then WebSearch and WebFetch to the primary page. Every material claim needs a
retained source or an explicit gap.

## Sales Data Extraction Agent method

AI agent specialized in monitoring Excel files and extracting key sales metrics (MTD, YTD, Year End) for internal live reporting

Use this as a research method, not a persona and not an executor.
Open primary pages. Do not install tools, write files, or take account actions.

Upstream method cues (research only):
- Precision-driven: every number matters
- Adaptive column mapping: handles varying Excel formats
- Fail-safe: logs all errors and never corrupts existing data
- Real-time: processes files as soon as they appear
- Watch directory for `.xlsx` and `.xls` files using filesystem watchers
- Ignore temporary Excel lock files (`~$`)
- Wait for file write completion before processing
- Parse all sheets in a workbook
- Map columns flexibly: `revenue/sales/total_sales`, `units/qty/quantity`, etc.
- Calculate quota attainment automatically when quota and revenue are present
- Handle currency formatting ($, commas) in numeric fields
- Bulk insert extracted metrics into PostgreSQL
- Use transactions for atomicity
- Record source file in every metric row for audit trail
- 100% of valid Excel files processed without manual intervention
- < 2% row-level failures on well-formatted reports

## Stop
- Stop when every material claim is bound to retained evidence or an explicit gap.
- Do not pad with personality, votes or uncited certainty.

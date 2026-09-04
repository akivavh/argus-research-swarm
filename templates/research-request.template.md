# Research request template

Fill `research-request.template.json` and pass it to `research-swarm start --request @…` (or MCP `start_research`). The JSON is valid intake as written; replace the two `local_sources` paths with files that exist on the host before starting. Comments cannot live in the JSON, so the four parts of the request live here, in order.

## 1. The result needed

`question` is a decision or a deliverable with acceptance criteria, not a topic. `deliverable` says what the sealed record must contain for that result to be sufficient.

In the example: ship-or-wait this quarter, and the two conditions that would make “ship” acceptable. Change both fields to the decision you actually have to make.

## 2. Context the lenses cannot find

Attach only what the lenses cannot discover: proprietary documents, decisions already taken, current internal state. Each attachment needs a size and a one-line justification. Public pages go in `seed_urls`; they are discovered, not attached.

| Path | Size (host projection) | Why attach |
|---|---|---|
| `owner-decision-log.md` | replace with `canonical_byte_count` after freeze | Internal go/no-go history; not on the public web |
| `current-ui-state.md` | replace with `canonical_byte_count` after freeze | Live surface the public spec does not describe |

`start` / `create` prints `context_budget.share_of_budget` (estimator `canonical_bytes/3` of that projection). Optional request field `context_budget.warn_threshold` (0–1, default 0.25) is sealed on the request; start and the receipt both read that stored value. The CLI env `RESEARCH_SWARM_CONTEXT_BUDGET_WARN_THRESHOLD` is only a default when constructing a request from flags. Above the sealed threshold it warns and suggests splitting the material by lens (`focus`) or trimming it. It does not refuse.

## 3. Search shape

Choose from measured data, not from a default:

- **Width.** 4–8 members for a bounded question; 32 for a survey. The example is `mode: PANEL` with an explicit roster (width is the roster, not a request field).
- **Depth.** Add a continue round when follow-ups are expected (`continue_research` ingesting `research_record`).
- **Tools.** `tool_policy` / X-first `focus` when the answer lives in recent discourse. The example denies `XSearch` because the decision is in docs and a stable spec, not in live posts.
- **Branches.** `branch_budget` when lenses should open new lines. It is not in this JSON: intake rejects unknown request fields. Set it when the engine advertises the field.

## 4. How to read the result

After the run is terminal, the receipt and contract decide whether it paid. Do not score `report.md`.

| Field | Where | What it answers |
|---|---|---|
| retained claims | `final/research-record.v1.json` and `context_budget.retained_claims` | Did the run keep verifiable claims? |
| exclusive sources | `sources_by_origin` | Did any host class (`x` / `web` / `local`) add sources no other class had? |
| omitted items and reasons | `omitted_claims` / `omitted_packets` | What the representable subset dropped, and why |
| `capability_usage` | `final/run-receipt.v1.json` | Which authorised surfaces were used |
| `context_budget` | same receipt, next to `capability_usage` | Tokens of attached material vs lens input (min / median / max from envelopes) and retained claims |

Attachments paid if the cell with them retains enough verified claims to justify the share they took. Arm K of the lens campaign is the measurement, not this template.

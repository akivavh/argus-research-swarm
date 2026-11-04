# Research request template

Fill `research-request.template.json` and pass it to `research-swarm start --request @…` (or MCP `start_research`). The JSON is valid intake as written; replace the two `local_sources` paths with files that exist on the host before starting. Comments cannot live in the JSON, so the four parts of the request live here, in order.

## 1. The result needed

`question` is a decision or a deliverable with acceptance criteria, not a topic. `deliverable` says what the sealed record must contain for that result to be sufficient.

In the example: ship-or-wait this quarter, and the two conditions that would make “ship” acceptable. Change both fields to the decision you actually have to make.

## 2. Context the lenses cannot find

Attach only what is own and central: proprietary documents, decisions already taken, current internal state — material the lenses cannot find outside. Each attachment needs its host-projected size and a one-line reason. Public pages and research already on the web go in `seed_urls`; they are discovered, not attached.

**Attached files keep discovery unless `retrieval` is `none`.** Outside BATCHES, `local_sources` with an empty `seed_urls` no longer imply an offline run. The controller dispatches `TOOL_CONTRACT_NONE` only when the request declares `retrieval: none` (`research_swarm/controller.py:1584-1589`). The CLI flag is `--retrieval {web,none}` on `research-swarm start`; omit it to leave the field unset (intake normalizes to `web` and warns when attachments have no seeds). Passing `--retrieval web` is an explicit choice. A `--request` JSON body is not overwritten by the flag. A NONE session starts with an empty tool list (`research_swarm/provider.py:2049-2054`). `tool_policy.allow` cannot restore search: `allow` is intersected with the contract, and the intersection with `NONE` is empty (`research_swarm/tool_policy.py:157-178`). `applied_native_tools` reports the tools the run dispatched (`research_swarm/tool_policy.py:199-217`), not an assumed WEB set — the previous receipt could name tools a NONE run never received. Set `retrieval: none` only when an offline digest of the attachments is the deliverable. #124.

Campaign G arm K (width 4, n=2, same question) measured the class:

- The two owner law documents paid: **+70 %** retained claims versus no attachments.
- Stacking three research reports already on the web on top of those laws did not add claims and saturated lenses: **+14 %** versus no attachments, below "laws only"; one lens reached 505k input tokens.

Runs: `rs_01M1PK5914F6X9A8RPPP24R5CP`, `rs_01M1PK59Y9QQ12Y0S6N2ZBPK4Y`, `rs_01M1PK5AW515M5ECWQCNPVD96F`, `rs_01M1PK5BZZTH46A3FCP2F00SXG`, `rs_01M1PK5D5A2ZH665GSF913JM5C`, `rs_01M1PK5EGAMATG6TGCH8JWKPNH`.

| Path | Size (host projection) | Why attach |
|---|---|---|
| `owner-decision-log.md` | replace with `canonical_byte_count` after freeze | Internal go/no-go history; not on the public web |
| `current-ui-state.md` | replace with `canonical_byte_count` after freeze | Live surface the public spec does not describe |

`start` / `create` prints `context_budget.share_of_budget` (estimator `canonical_bytes/3` of that projection). Optional request field `context_budget.warn_threshold` (0–1, default 0.25) is sealed on the request; start and the receipt both read that stored value. The CLI env `RESEARCH_SWARM_CONTEXT_BUDGET_WARN_THRESHOLD` is only a default when constructing a request from flags. At or above the sealed threshold it warns and suggests splitting the material by lens (`focus`) or trimming it. It does not refuse. The 25 % warning is the brake, not the goal: stay below it by attaching only the own, central files; do not fill the share with public material.

Prior web research (Heavy or similar) is untrusted operator text, not a sealed record. Put already-located public URLs in `seed_urls` and the selected export in `local_sources`; start a new run. Prefer the conversation `load-responses` JSON (agents + queries); grok.com Markdown omits those. Keep a PDF only as backup. Do not paste a UI source counter or the raw search-hit list. Recipe: [`templates/heavy-web-handoff.md`](heavy-web-handoff.md). Do not `continue_research` from a chat. Refs #158.

## 3. Search shape

Choose from measured data, not from a default:

- **Width.** 4–8 members for a bounded question; 32 for a survey. The example is `mode: PANEL` with an explicit roster (width is the roster, not a request field).
- **Depth.** Add a continue round when follow-ups are expected (`continue_research` ingesting `research_record`).
- **Search order.** New requests seal `research-request.v1.3` and default to `search_plan: {"default": "x_first", "members": {}}`. Choose `parallel` for both XSearch and WebSearch in the first observable research turn, or `web_first` for web discovery first. Member overrides use exact roster member IDs. The example explicitly selects `web_first` and denies `XSearch` because its decision is in docs and a stable spec. An X-led WEB plan with denied X is rejected before execution; the plan grants no tools. NONE and assigned lots retain their existing restrictions and report the plan as not applicable. Continuations inherit the entire parent plan unless replaced explicitly.
- **Branches.** `branch_budget` when lenses should open new lines. It is not in this JSON: intake rejects unknown request fields. Set it when the engine advertises the field.

## 4. How to read the result

After the run is terminal, the receipt and contract decide whether it paid. Do not score `report.md`.

| Field | Where | What it answers |
|---|---|---|
| retained claims | `final/research-record.v1.json` and `context_budget.retained_claims` | Did the run keep verifiable claims? |
| single-origin sources | `sources_by_origin` | Did any host class (`x` / `web` / `local`) add sources no other class had? |
| omitted items and reasons | `omitted_claims` / `omitted_packets` | What the representable subset dropped, and why |
| `capability_usage` | `final/run-receipt.v1.json` | Which authorised surfaces were used |
| `context_budget` | same receipt, next to `capability_usage` | Tokens of attached material vs lens input (min / median / max from envelopes) and retained claims |

Attachments paid when they were own and central (arm K, +70 % retained claims). Public reports stacked on that class did not (+14 %, below "laws only"). Score `context_budget.retained_claims` against the share attached material took.

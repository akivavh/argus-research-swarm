# Mechanisms, gaps, and alternatives

All local paths and line anchors below refer to `8168df2`; implementation must
recheck them after rebasing. This is an inventory for a proposal, not a new ADR.

## Existing internal mechanisms

| Concern | Existing artifact / mechanism | Reuse and concrete gap |
|---|---|---|
| Intake and canonical request | `research_swarm/intake.py:50,436`; `models.py:606`; `usage_budget.py:17`; `schemas/research-request.v1.1.schema.json`, `v1.2` | Unknown fields fail closed; normalized request is sealed. No `search_plan` field or explicit old/new plan semantics. |
| Roster identity | `roster.py:254` (`seal_roster_member`), v1/v2 validation; `service.py:1877` validates tool-policy member IDs | Reuse member IDs and roster digest. Put per-run overlays in the request, not immutable profile content. |
| Templates and presets | `roster_template.py:31,254,340,699`; `team_presets.py:99`; `service.py:1835` | Topic-free templates already remap member tool policy to slots; reuse the mapping for plans. Explicit tool requirements and old template hashes must survive. |
| Native tool boundary | `tool_policy.py:150-204`; `provider.py:65-109,224` | WEB includes X; policy only narrows; NONE and ASSIGNED are separate grants. Existing `web-tools.v2` includes X, so no new tool family is needed. |
| Prompt and retries | `provider.py:151,171,194,553,5238`; `controller.py:152,162,4733` | #269 has seeded X/Web retries, fresh sessions, mission continuation. Choice remains heuristic; initial prompt/execute-now/method overlay do not use a sealed plan. |
| Required-tool reporting | `controller.py:2921,5137`; `roster_delivery.py:77-173`; tests for #270 | Member-wide attempted-tool union and warnings exist. A miss does not currently schedule a new attempt. Avoid redefining all #270 misses as empty results. |
| Claim lineage and classification | `controller.py:600,789`; `source_origin.py:30,326,361,424` | X/web/local origins, `discovered_via`, strict qualifying support, and X mirrors from #277 exist. `apply_only_x_claim_followup` records a pending obligation, not execution. |
| Exact source evidence | `controller.py:5711` (`_merge_claims`); `retention.py`; `contracts/eligibility.py`; `contracts/compiler.py:981,1238` | Reuse retained bytes, exact citations, authority and support/contradiction predicates, ledger revisions, and frozen compiler. No follow-up truth flag may bypass them. |
| Same-claim adjudication | `controller.py:3854-3934`; `DynamicBranch.root_claim_id` | An exact restatement of a rooted claim adds evidence to it. Ordinary multi-claim output is attempt-namespaced; more than one root-level row in a rooted branch is rejected. Batched follow-up needs a narrow host whitelist of target IDs/text hashes, not arbitrary model ID reuse. |
| Prompt evidence closure | `controller.py:2100`; `provider.py:4891-4980`; tests for #266 | `known_evidence` binds canonical support after deduplication; closure retains claim parents and source `parent_source_id`, `discovered_via`, `version_of_source_id`. Use it for follow-up roots, including peer-owned canonical support. |
| Scheduling/recovery | `controller.py:1338,1373,1461,6842`; checkpoints and staged merge | Reuse planned/running/completed boundaries, deterministic IDs, ambiguous-attempt fail-closed recovery, and optional verification phase ordering. No separate worker loop. |
| Adversarial verifier | `adversarial_verification.py:254,276,328`; `controller.py:6842` | Reuse batched phase scheduling/checkpoints and pre/post snapshots. Its output is verdict + source IDs, not a second canonical packet. Extend only the target binding/normal packet merge for web-follow-up; do not sample away targets or equate `confirmed` with `x_verified_web`. |
| Budget/control | `usage_budget.py:272`; `service.py:1897,2237`; `controller.py:2312-2437`; campaign reservations | Existing estimate is per lens + one median retry allowance, not an estimate for a new web batch per member. Extend current estimation/reservation/dispatcher inputs for that future phase. #275 adds infra-retry ledger accounting, not a new generic admission layer. Host verification already operates independently of worker proposal `branch_budget`; reuse that distinction, never raise it. |
| Final receipts | `service.py:4271-4456`; `source_origin.py`; `capability_usage.py`; `scripts/replay_sealed_run.py` | Reuse published-subset recount, trace-derived call totals, and origin classification. Add member/phase attribution and plan/follow-up coverage without rewriting old totals. |
| Capacity/qualification | `catalog.py:102,253,330,3715,4091`; `capacity_live.py:148,204,338`; `models.py:497-557` | Capacity pack currently accepts exactly `web-tools.v1`. Provider preflight proves only WebSearch/WebFetch help/binary markers. Need a separately evidenced X contract, not relabeling existing qualification. |

The capacity runner currently expects WEB commands allowing XSearch while the
pack validator labels only `web-tools.v1`. This mismatch is an observed
integration risk for the proposed migration, not a proven new defect to repair
by hypothesis in this task. Retain and explain old evidence; require new X
evidence before treating the new contract as calibrated.

Useful existing regression suites include #108 lineage, #119 verification,
#125 proposition identity, #266 evidence closure, #268 policy, #269 retries,
#270 tool ledger, #277 mirrors, #120 campaign reservations, #138 budgets,
#243 cancellation, checkpoint recovery, runtime policy, and roster templates.

## External alternatives: orientation inspected 2026-11-03

Only primary documentation/repositories were relied on. Metadata was read via
`gh repo view`; no library was installed or provider called. The descriptions
below identify candidate reuse; they are not an audited absence proof for
features not observed and are not swarm-retained decision evidence.

| Alternative | Primary sources / maintenance / license | Fit and reuse decision proposed for review |
|---|---|---|
| Grok Build native tools and `/deep-research` | [Modes](https://docs.x.ai/build/modes-and-commands), [public native workflow description](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/04-slash-commands.md), [permissions](https://docs.x.ai/build/features/permissions); [repo](https://github.com/xai-org/grok-build), not archived, pushed 2026-09-29; Apache-2.0 | Native research already gathers structured evidence and independently verifies claims with coverage limits. Reuse the installed adapter's tools and permission boundaries. Public description does not establish an Argus-compatible sealed request/member plan or same-claim ledger import; replacing the controller would enlarge scope and is separately evaluated in #173. |
| xAI native X + web tools / official SDK | [X Search](https://docs.x.ai/developers/tools/x-search), [usage details](https://docs.x.ai/developers/tools/tool-usage-details), [function calling](https://docs.x.ai/developers/tools/function-calling), [SDK](https://github.com/xai-org/xai-sdk-python), not archived, pushed 2026-10-30; Apache-2.0 | X has keyword, semantic, user, and thread variants. Native calls can be attempted or fail; usage is a distinct observation. Parallel tool support is not proof this pinned CLI can guarantee both channels in its first turn. Reuse trace vocabulary; do not migrate to API/SDK or claim exact CLI compatibility from API docs. |
| GPT Researcher | [repository](https://github.com/assafelovic/gpt-researcher), [maintainer documentation](https://gptr.dev/); not archived, pushed 2026-10-10; Apache-2.0 | Maintained search/scrape/report implementation provides an external comparison for parallel source collection. Its documented cited report does not establish the specific sealed member policy and immutable evidence/claim contract required here. No code import proposed; Argus already has the required lifecycle and retention primitives. |
| LangChain Open Deep Research | [repository](https://github.com/langchain-ai/open_deep_research), [license](https://github.com/langchain-ai/open_deep_research/blob/main/LICENSE); archived 2026-08-21; MIT | Useful historical comparison for configurable research/final-report stages, but it is not a maintained candidate. Do not choose it as new infrastructure. |

No public implementation was observed that can be dropped into Argus and satisfy
the exact sealed-plan + policy + same-claim evidence + receipt contract. This
limited inspection does not prove none exists. The residual gap visible in
Argus is narrow: resolve a plan, enforce/report its allowed obligations, and
schedule native member-batched follow-up work with a narrow target binding
before final synthesis.

## Alternatives inside Argus

1. **Profiles/prompt text only:** zero new host mechanism, but reproduces the
   pending-only follow-up gap and cannot seal/enforce a plan. Keep as baseline.
2. **Use adversarial verdicts as web verification:** low apparent effort, but
   does not create exact web evidence on the target claim. Reject this shortcut.
3. **Native batch phase per member (recommended):** reuse verification scheduling,
   checkpointing and source retention. Add a narrow host-whitelisted target
   mapping for ordinary exact claim/evidence rows and #266 multi-target closure.
   Preserve per-member policy and every claim instance. No new batch framework,
   verdict-only shortcut, sampling, or arbitrary target cap is needed.
4. **Rooted follow-up branch per claim:** existing exact-text binding can work,
   but repeated invocations duplicate context and cost as targets increase.
   Do not choose this before a real byte/closure/adapter limit demonstrates
   batching insufficient. This inspection found a fixable batch binding gap,
   not evidence that native batching is insufficient.
5. **Replace orchestration with a workflow/framework:** not necessary for this
   issue. It also raises new retention/import/control compatibility work.

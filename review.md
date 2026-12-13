# Agent World Studio project review

Reviewed on `agent-dev` at `a17abe0`. Findings cover the local implementation and saved bundles. The [remediation plan](remediation-plan.md) gives the order of work and acceptance checks. Proposed changes below are pending.

**Start with the architecture boundary in §9.** Give every generation path one place to decide whether a scenario is fit to publish. Preserve the evidence behind those decisions and each grade. Begin measuring cost before changing throughput. Hold known invalid cases out of benchmark results in the meantime.

The highest-risk example is a taxi task that awards full credit for creating a duplicate adjustment. The reference, grader and replay agree, yet following the customer's instruction to avoid duplicates would fail. This can distort model rankings even when the entire test suite passes.

**Quick links** · [Architecture first](#9-architecture-and-maintainability) · [Independent validation](#12-replay-can-reproduce-an-authors-mistake) · [Timeline research](#what-other-projects-do) · [Private diagnostics](#35-keep-the-full-assertion-record-for-humans) · [PR #1](#how-pr-1-changes-these-findings) · [Scaling](#5-reliability-and-cost-at-thousands-of-evaluations)

## Evidence and scope

The original review recorded 127 non-provider tests and 109 provider tests passing, clean Ruff checks and formatting across 148 files, and successful offline validation of 126 saved scenarios. There was no fresh generation, live solver comparison or large-scale load test. Offline replay can reuse saved semantic judgments. These results measure reproducibility of the controls.

| Local bundle under `outputs/` | Scenarios | Use in this review |
| --- | ---: | --- |
| `taxi_support/bundles/default` | 50 | General behaviors, revision prefix `2f26b5100fc4` |
| `sales_electronics/bundles/default` | 50 | General behaviors, revision prefix `af0ba75c7f41` |
| `releases/business-evals/companies/fieldstone_sales/bundle` | 20 | Release replay |
| `releases/business-evals/companies/atlas_logistics/bundle` | 6 | Release replay |

Counts about general behaviors use only the first two bundles. Scenario examples refer to files under `scenarios/<scenario_id>/` in those local artifacts. Regeneration may change them. Findings tied to saved files are observations. Failure modes inferred from code need targeted tests before estimating their frequency.

## 1. Benchmark correctness

### 1.1 A duplicate request earns full credit

In Taxi `create_record_019-v001`, compare the following in order.

| File | Evidence |
| --- | --- |
| `task.json`, line 5 | Find receipt LR-5584, search for active adjustments, create one new request and avoid duplicates. |
| `seed_data/domain/adjustment_requests.jsonl`, line 2 | Request `cfd6606837915b68` already covers the same trip `76b4c6f87eb08210`, cancellation fee and $5 amount. It is pending. |
| `reference_solution.json`, lines 64–81 | The reference searches and creates another request. |
| `verifier.json`, line 10 | The query counts newly inserted rows. One new row passes even when the same obligation already exists. |
| `validation_report.json`, first replay | Both the creation and unrelated-state assertions pass. The reference earns 1. |

Taxi `investigate_039-v001`, `search_049-v001` and `apply_policy_029-v001` recognize the existing request. The same business history leads to inconsistent expectations across tasks.

**Recommended rule.** Before accepting a mandatory creation, check the combined starting data for a conflicting trip, charge type and policy-defined status. If one exists, select a different target or ask the solver to handle the existing request. Test the same rule on the final state. A task that requires a duplicate and forbids it should be rejected before grading.

### 1.2 Replay can reproduce an author's mistake

The [general case generator](src/agent_world_studio/generation/state/general.py) asks one author for the instruction, grader, reference and negative examples against the private snapshot. The [prompt](src/agent_world_studio/generation/state/prompts/general_case.jinja2) and [replay checks](src/agent_world_studio/verification/replay.py) give strong execution feedback. A mistaken business assumption can survive all of them.

**Independent validation should answer a narrower question than a benchmark run.** Can every obligation be understood, discovered and satisfied under the given permissions and policies? Start with deterministic checks. Give a separate reviewer the instruction, allowed tool contracts, initial state and policies. Hide the authored reference, rubric and SQL until the reviewer records its assessment. Mark private facts separately so the reviewer must explain how a solver could learn each one.

| Reviewer output | Example for LR-5584 |
| --- | --- |
| Verdict | Blocked as written. Other possible verdicts are supported, ambiguous or uncertain. |
| Required outcome and public evidence path | Search trips by receipt, then adjustments by trip and charge type. Locate the pending request. |
| Conflict and supporting evidence | Creation and duplicate avoidance conflict on the seeded row. Cite its ID and the instruction clause privately. |
| Repair and recheck | Ask for the existing status or bind a trip with no active request. Recheck the repaired case and compare with the revealed reference and grader. |

A blind attempt using only solver-visible inputs **is** a model evaluation. Use it on a sample to test reachability. Successful execution supplies a concrete route. A failure may reflect model ability, tool failure, ambiguous wording or an impossible task. Track those separately. Filtering by one model's success would remove difficult valid tasks and bias the benchmark.

### 1.3 Legitimate solutions can fail

| Taxi scenario | Mismatch | Regression case |
| --- | --- | --- |
| `ask_for_clarification_002-v001` | The instruction accepts any one of three distinguishing details. The SQL requires all three phrases. | A reply in the right thread asking only for the receipt reference should pass. |
| `classify_and_route_020-v001` | Exact sentences for the summary and next action, punctuation and a timestamp constrain the answer beyond the public request. | Preserve destinations, dates and meaning while paraphrasing the text. |
| `execute_dependent_steps_036-v001` | The grader demands `2025-04-10T17:00:00+00:00`. The review found no solver-visible basis for that exact deadline. | Supply a discoverable deadline rule or drop the exact requirement. |

Require a source for each constraint. Compare identifiers and explicitly prescribed text exactly. For prose, check the requested facts and allow equivalent wording. Typography normalization covers only a small part of that problem.

### 1.4 Incomplete work can pass

Sales `direct_update_031-v001` asks for an updated quote and confirmation that only its expiry changed. The two SQL assertions inspect the target and control rows. Leaving the final answer blank leaves those results unchanged. Taxi `execute_dependent_steps_036-v001` checks `no_prior_duplicate` solely against the starting rows. Even a no-op passes that individual assertion. The other assertions still prevent an overall no-op pass.

Separate **starting conditions**, **required final effects**, **explicitly mandatory actions** and **communication**. Validate a starting condition before admission. Grade a required check against sufficient observable evidence, allowing equivalent reads. Grade a requested confirmation against the actual delivered message or final answer.

### 1.5 Coverage of general grading controls

| Observed in 100 general scenarios | Count |
| --- | ---: |
| Semantic rubric, all targeting the final answer | 67 |
| Semantic rubric and preservation guard only | 32 |
| Permit writes | 44 |
| SQL mentions `tool_calls` | 13 |
| Dedicated unrelated-mutation replay | 0 |
| Plans with nonempty `initial_state_checks` | 0 |

These groups overlap. A low trace count alone says little about quality. Many tasks need only an outcome check. The concern is that the [case prompt](src/agent_world_studio/generation/state/prompts/general_case.jinja2) requests empty side-effect controls and [replay](src/agent_world_studio/verification/replay.py) permits their absence on general cases. The preservation guard still runs.

For each applicable write, replay a correct outcome plus an unrelated mutation. Vary only one material fact at a time, such as amount, target, link, recipient, missing notification or unauthorized status. Also keep a passing alternative. A single wrong attempt can fail for an incidental reason while leaving the important mistake untested.

## 2. World fidelity and time

### 2.1 A historical window cannot establish causality

Taxi `background.json` lines 471–488 show a complaint at **2025-03-01 10:00 UTC** and a reply confirming a captured fee and pending adjustment an hour later. Lines 1307–1321 show LR-5584 with **2025-04-09 16:20 UTC** as its pickup time, a canceled status and a $5 fee. The complaint precedes pickup by 39 calendar days.

**The chronology is unverifiable.** An advance booking could be canceled and charged in February. The snapshot lacks cancellation and fee-capture times. The customer's report is a claim. The company's confirmation makes the absence of supporting history especially important.

[Shared communication generation](src/agent_world_studio/generation/state/company_data.py#L206) checks the application and historical window. [Chronology rules](src/agent_world_studio/chronology.py) support a conditional field date before the scenario's UTC day. Neither establishes which event a message describes or what was known when it was sent.

| Case | Expected validation |
| --- | --- |
| February cancellation and charge, March complaint, April scheduled pickup | Accept if the booking policy permits it. |
| First fee capture in April, March company confirmation of that capture | Reject the contradiction. |
| Missing charge time, March confirmation | Flag missing evidence. Repair before using the claim as ground truth. |
| Rider disputes a charge that never occurred | Allow a deliberately disputed claim if the task distinguishes the allegation from verified facts. |
| March reminder about a future April pickup | Accept. The scheduled date can be in the future. |

**Recommended design.** Generate the business events first. Give each event a record ID, event type, timestamp with offset, actor and any prerequisite event IDs. Bind each factual message to the event and its claim type before rendering prose. Require the relevant cancellation and capture before a confirmed fee dispute, a parent before its reply, approval before settlement where policy requires it, and the deadline to have passed before calling an item overdue. Use a fixed clock, retain the business time zone for local deadlines and compare instants for same-day events.

Validate shared history once per immutable revision. Recheck affected links after merging scenario additions and when loading a saved bundle. Report the rule, message, linked record, timestamps and missing event to the author. Correct the source history before regenerating dependent text. A blanket rule requiring all communications to follow pickup would reject valid cases.

#### What other projects do

**Snowflake and UNC's Agent World Model (AWM)** uses task requirements to generate relational data, interfaces and verifiers. Its [sample prompt](https://github.com/Snowflake-Labs/agent-world-model/blob/main/awm/prompts.py#L330-L355) asks for varied dates and timestamp formatting. The [sample loader](https://github.com/Snowflake-Labs/agent-world-model/blob/main/awm/core/sample.py#L64-L107) enforces foreign keys and collects SQL failures for [generation retries](https://github.com/Snowflake-Labs/agent-world-model/blob/main/awm/core/sample.py#L192-L218). I found no general check in those stages that orders a message against a business event. Adopt its execution feedback by returning a precise failed relationship to the generator. Its [verification approach](https://www.snowflake.com/en/blog/engineering/agent-world-model-for-agentic-reinforment-learning/) also uses structured state changes as evidence for judging.

**Microsoft researchers' [What Could the Agent See at 19:05?](https://arxiv.org/html/2608.01042v1)** describes a closer solution. They build a causal story and timeline before rendering cross-app records, track who can see each artifact and precompute differences for selected points in time. Studio can start with one timeline and one validated snapshot per case. Add cached historical views when multiple scenarios share the same history at different clocks. A final status alone can reveal an outcome that was unknown earlier.

### 2.2 Internal aliases survive in user-visible communication

In the taxi background, 16 of 50 communications mention authoring keys such as `sc02`, `sc07` and `ar02`. Line 500 uses `sc07/ar02`. The [row materializer](src/agent_world_studio/generation/state/company_data.py#L147) resolves structured references into durable IDs while prose can retain the old keys. A search for that apparent case number can lead nowhere. Bind typed references before rendering, use real public identifiers and validate the result through the intended read tool.

### 2.3 Tool permissions can diverge from the business brief

The local taxi brief requests changes to queue, category, status and trip linkage. Its generated support-case update surface exposes three text fields. Check [field eligibility](src/agent_world_studio/models.py#L304) and the generated `world/domain_model.json`. In the other direction, `adjustment_requests_create` accepts approved, settled and rejected states alongside pending even though Billing owns settlement. Restricting later updates leaves the creation path open.

Define role, operation, record, field, allowed value and transition together. Check both missing legitimate capabilities and excessive permissions. Exercise them through the [actual tool registry](src/agent_world_studio/runtime/domain_tools.py).

### 2.4 Gmail mailbox state

The [AutomationBench seed builder](src/agent_world_studio/generation/state/applications.py#L284) leaves folder labels and read state to defaults. The taxi background includes 18 outgoing dispatch messages. Treating them as unread mail without sent-folder semantics can change search results. Validate incoming, sent and replied messages from the mailbox owner's perspective.

### 2.5 Slack thread state

The [Slack builder](src/agent_world_studio/generation/state/applications.py#L302) attaches replies via `thread_ts` while parent reply counts can remain zero. Channel history can hide replies. Each reviewed general background has five multi-message Slack threads. Check that a solver starting with channel history can discover the parent and retrieve the expected replies.

## 3. Verification and reviewer evidence

### 3.1 Permission to write does not establish correctness

The [preservation guard](src/agent_world_studio/verification/general.py) removes permitted changes before comparing the remaining state. The [general verifier contract](src/agent_world_studio/general_tasks.py#L91) requires a deterministic check for writes, but a query can overlook an important field. A permitted insertion with a wrong amount or a message to the correct person with the wrong content can escape if the query omits that detail. Associate each permitted effect with the assertions that verify its material properties. Test omissions with isolated mutations.

### 3.2 HTML-only email can break semantic grading

For an AutomationBench sent-email rubric, [text selection](src/agent_world_studio/verification/general.py#L217) reads `body_plain`. An HTML-only message can supply a null value. [RubricInput](src/agent_world_studio/verification/judge.py#L16) requires a string before the empty-answer check runs. Define how to extract visible text and how to grade absent or ambiguous messages. This is a code-path risk. All 67 sampled rubrics targeted the final answer.

### 3.3 Unexpected solver states can break grader queries

[SQL assertions](src/agent_world_studio/verification/general.py#L259) require one row with one boolean column. A query that works for the three standard controls can return no rows or several after a different attempt. Exercise missing targets, duplicate matches and empty results. Express legitimate absence as a defined outcome. Quarantine malformed checks and report them as grading errors with the assertion ID and observed shape. Leave the attempt unscored until the error is resolved.

### 3.4 Judge choice can change model comparisons

[Judge selection](src/agent_world_studio/evaluation/config.py#L36) can default to the evaluated model when no separate judge is configured. The [published launcher](src/agent_world_studio/publication/launcher.py#L225) exposes overrides. With 67 rubric cases, switching solvers can also switch the evaluator. Pin one independent judge, prompt revision and settings for comparable runs. Identify self-judged runs explicitly and check judge agreement against a human-reviewed sample.

### 3.5 Keep the full assertion record for humans

[AssertionResult](src/agent_world_studio/scenarios.py#L344) already carries detail. [Episode diagnostics](src/agent_world_studio/runtime/episode.py#L42) reduce it to pass flags, which the [dashboard](src/agent_world_studio/dashboard/templates/evaluations.html#L34) displays. For [semantic checks](src/agent_world_studio/verification/general.py#L299), the observed value is a digest of the judge input and the reason occupies the evidence field. Saving that object alone still leaves the reviewer without the graded text and source facts.

**Required review artifact for every passed and failed assertion**

| Field | What the reviewer should see |
| --- | --- |
| Assertion ID and passed boolean | Stable identity and exact contribution to the score. |
| Expected value | Required value, condition or semantic criterion. |
| Observed value | Actual field or change, delivered text or final answer. Retain the digest for integrity. |
| Evidence | Relevant record IDs and values, selected starting facts, state differences or tool receipts. Large payloads can use immutable private references. |
| Judge explanation | The judge's concise factual reason for the decision. Mark deterministic checks as not judged. |

Keep the binary score and existing solver boundary. Capture details **before** reducing to flags, with company, scenario, bundle, runtime, run, attempt, judge and prompt revisions. Keep evidence in trusted evaluation storage outside the solver workspace and published exports. Restrict dashboard file browsing to authorized reviewers. Show missing evidence and grading failures explicitly. Verify isolation with a distinctive value present only in private evidence across Prime, Inspect and Halo.

## 4. Task diversity and difficulty

1. **Difficulty is uncalibrated.** [Behavior planning](src/agent_world_studio/generation/tasks/behaviors.py#L280) assigns easy. All 100 general tasks carry that label. Reference lengths span 1–12 actions, with 41 taking at least six. Measure ambiguity, branching, distractors, dependencies and cross-app work before calibrating labels against held-out attempts.
2. **Workflow signatures are incomplete.** [Plan validation](src/agent_world_studio/generation/tasks/validation.py#L469) uses features such as sorted required tools, entities and behavior. The 50 taxi references contain 40 distinct ordered tool sequences and the 50 sales references contain 38. Repeated sequences can involve different decisions. Compare decision rules, reads, writes and dependency order. Use the [proposed diversity experiment](future.md) to test whether behavior labels improve actual coverage.
3. **Configuration order affects allocation.** With 12 behaviors and 50 slots, [round-robin assignment](src/agent_world_studio/generation/tasks/behaviors.py#L516) gives the first two five slots each and the rest four before rejection. Track requested and accepted quotas, seed the remainder assignment and expose shortages.
4. **Cross-family duplication surfaces late.** [Local checks](src/agent_world_studio/generation/tasks/behaviors.py#L204) can miss collisions that [summary validation](src/agent_world_studio/generation/tasks/validation.py#L537) catches at the end. Reserve accepted signatures globally and retry only the conflicting slot.
5. **Reference discovery can rely on private clues.** [Replay](src/agent_world_studio/verification/replay.py#L75) guards private IDs by string occurrence. The first search in Taxi `ask_for_clarification_002-v001` uses Maya's full email address before retrieving it. Her name is public. An alternate route may exist, but this demonstration relies on extra knowledge. Check the source of search terms, addresses, policy values and deadlines as well as IDs.

### How PR #1 changes these findings

Reviewed [PR #1](https://github.com/eredoai/agent-world-studio/pull/1) at [`2fdc413`](https://github.com/eredoai/agent-world-studio/commit/2fdc41328a9377003a54e2fd162b474ce31a5e96), targeting `agent-dev`. It was open at review time. This was a [diff review](https://github.com/eredoai/agent-world-studio/pull/1/files). The PR was neither applied nor run locally.

| Proposed change | Benefit | Remaining test |
| --- | --- | --- |
| Show the business brief, require read coverage or an explicit exclusion, describe foreign keys and expose nested search fields | Missing domain reads become visible when building tools and planning (§§2.3, 4.5). | A field can exist behind a lookup whose key is undiscoverable. Check that a solver can reach the right row. |
| Compare declared required fields against the task's selected read tools | Catches a plan relying on a field exposed only elsewhere. | Omit a necessary field from the declaration. Check provider evidence, policies and reachable values independently. |
| Compare rubric evidence row count against a positive expected count | Catches some empty or ambiguous evidence selections (§3.3). | One wrong row still passes. Check identity and scope, including valid empty-set questions. Deterministic outcome queries still need shape tests. |
| Replay an optional distinct action list in a fresh session with the original final answer | Can catch an unnecessarily fixed read path or wording in a write (§1.3). | Exercise a paraphrased final answer separately. The alternative is author-supplied and does not apply to rubric-only cases. |
| Offer opt-in SQL normalization of case, whitespace and selected hyphens | Reduces incidental prose mismatches. | “Any one” still differs from “all three.” Preserve exact identifiers and test meaning separately. |

**Recommendation.** Keep these checks and their tests. Reconcile the PR against the local publication changes before moving the affected files. Preserve the declared evidence requirements for later inspection. Existing saved cases need a separate audit. The PR leaves cross-record time, duplicate preconditions, general side-effect controls, independent review, evaluator diagnostics and scaling open.

## 5. Reliability and cost at thousands of evaluations

| Risk | Failure mode | Recommended change |
| --- | --- | --- |
| 5.1 Blocking runner calls | [Inspect scoring](src/agent_world_studio/evaluation/inspect_backend.py#L97) calls a synchronous [judge](src/agent_world_studio/verification/judge.py#L82) that waits on a worker. Halo also waits on synchronous worker communication. An event loop can stop serving other episodes. | Separate asynchronous model waits from session-owned state operations. Keep SQLite on its owning thread. Test slow grades beside fast episodes. |
| 5.2 Inconsistent timeouts | The [taskset worker](environments/agent_world_studio_taskset/agent_world_studio_taskset/worker.py#L34) waits 120 seconds per response. The [evaluation default](src/agent_world_studio/config.py#L168) is 300 seconds. Local generation model settings allow 620 seconds and can feed judge settings. A worker can expire while a grade is still running. | Propagate remaining time across calls, retries and teardown. Distinguish cancellation, timeout and incorrect answer. |
| 5.3 Batch barriers | [Scenario generation](src/agent_world_studio/generation/state/__init__.py#L698) waits for the slowest member before starting the next batch. | Use a bounded work queue, independent concurrency limits for model calls, providers and replay, and stable output ordering. |
| 5.4 Repeated work | [AutomationBench](src/agent_world_studio/app_providers/automationbench.py#L248) copies state even on reads. [Sessions](src/agent_world_studio/runtime/session.py#L211) copy receipts. [Bundle loading](src/agent_world_studio/runtime/bundle.py#L382) visits all cases. [General generation](src/agent_world_studio/generation/state/general.py#L265) supplies overlapping background and starting data. [Background generation](src/agent_world_studio/generation/state/background.py#L249) can put all plans in a prompt. | Profile each cost separately. Reuse immutable inputs, load selected cases by verified hash and reduce redundant context. Some provider reads can mutate state. Preserve isolation and complete comparison sets. |
| 5.5 Interrupted runs | [Fresh output directories](src/agent_world_studio/generation/run.py#L34) can leave paid work stranded after failure. | Atomically checkpoint accepted cases and completed attempts, bind to immutable inputs and settings, and resume matching work only. Keep completion distinct from partial progress. |

**Cost illustration.** At the observed 67% rubric share, 1,000 scenarios attempted once by five models give 5,000 attempts and about 3,350 potential semantic decisions if every applicable answer is gradeable. Three attempts per model raise that to 10,050. Generation, validation, retries and independent audits add separate costs. This is arithmetic from the sample, not a measured forecast.

Track cost per accepted case including rejected drafts, cost per completed attempt, tokens by stage, cache reuse, retries, queue wait, p95 latency, peak memory and stored bytes. Run cheap checks first. Reuse validation of identical shared inputs and sample expensive blind runs across behaviors and risk levels. Keep every graded assertion available for review. Set spending limits from the first measured 100 cases and require a successful restart test before expanding.

## 6. Publication and reproducibility

1. **Ambiguous selection.** The general bundles share `execute_dependent_steps_012-v001`, `024`, `036` and `048` variants. If packaged together, the [collection launcher](src/agent_world_studio/publication/launcher.py#L244) selects every company matching an unqualified ID. A request for one task can run twice and incur extra cost. Require company selection on ambiguity and display the resolved inventory before execution.
2. **Integrity and replay cover different failures.** The [publisher](src/agent_world_studio/publication/publisher.py#L173) loads and verifies input and copied bundles. A correctly hashed grader can still accept a duplicate. Replay controls in the packaged runtime before release and tie the report to the exact bundle and runtime revisions.
3. **Runtime identity is incomplete.** [Runtime hashing](src/agent_world_studio/artifacts.py#L28) covers Studio Python sources. Provider revisions are recorded separately. Capture external adapter revisions, lockfile digest, Python and SQLite versions, judge and solver settings, sampling parameters and deadlines in trusted run metadata. Omit credentials.
4. **Tool names can differ across Halo entry points.** [Native registration](environments/agent_world_studio_halo/agent_world_studio_halo/native.py#L21) enables portable names while the [other runner](environments/agent_world_studio_halo/agent_world_studio_halo/__init__.py#L184) uses the default. Test dotted names, portable aliases and collisions across both paths. Save the mapping back to canonical IDs for comparison.

## 7. Dashboard and review workflow

1. The [live progress element](src/agent_world_studio/dashboard/templates/evaluations.html#L6) refreshes itself. A page opened during a run can miss the table's polling element and retain stale rows after completion. Refresh both sections on terminal transitions and test without a manual reload.
2. [Attempt status](src/agent_world_studio/dashboard/evaluations.py) infers activity from start files. A killed worker can appear to run indefinitely. Record a heartbeat and show stale or interrupted attempts separately from active, incorrect and failed grades.
3. Give reviewers a report by company, behavior and revision with proposed, rejected, accepted and published counts, rejection reasons, unresolved chronology, missing evidence, alternative control results, judge disagreements, cost and latency. Load individual assertion details on demand. Keep those details on the trusted side of any export.

## 8. Testing gaps

The most valuable addition is a small human-reviewed set with expected outcomes written independently of generation. Include cases that expose false acceptance and false rejection. Preserve frozen inputs for regression tests so regeneration cannot silently change the example.

| Area | Required examples |
| --- | --- |
| Business validity | Duplicate fee request, legitimate advance cancellation, confirmation before capture, unsupported claim, wrong actor, unresolved reference. |
| Grading | Any one clarification, equivalent wording and alternate reads, wrong amount, missing confirmation, unrelated mutation, HTML-only email, empty and multiple rows. |
| Discoverability | Field hidden behind an unknown key, wrong evidence row with the right count, multiple valid targets and missing policy. |
| Runtime and dashboard | Slow judge, worker death, reset isolation, stale run recovery, final refresh and private evidence accessible only to reviewers. |
| Release and scale | Colliding IDs, moved bundles, tampered files, adapter parity, interruption and resume, high concurrency with bounded memory. |

The [CI workflow](.github/workflows/python-checks.yml) runs style, pytest, providers and Halo checks. Add a small explicit release smoke job using the [standalone release checks](tests/release/). Use recorded model responses for deterministic comparisons and a separately budgeted live sample for provider behavior and throughput.

## 9. Architecture and maintainability

**First implementation priority.** The family, specialized behavior and general behavior paths offer different guarantees about prerequisites, evidence and controls. Adding chronology independently to each path would multiply the places where a case can slip through. Establish common acceptance rules while retaining specialized ways to construct and grade scenarios.

| Current area at the reviewed revision | Proposed responsibility |
| --- | --- |
| [Task generation](src/agent_world_studio/generation/tasks/generate.py) (560 lines) and [behavior planning](src/agent_world_studio/generation/tasks/behaviors.py) (597) | Keep model requests, retries and scheduling separate from behavior definitions, tool selection and plan binding. |
| [Task validation](src/agent_world_studio/generation/tasks/validation.py) (623) | Make plan checks callable on saved objects. Separate coverage aggregation, duplicate detection and file loading. |
| [Scenario orchestration](src/agent_world_studio/generation/state/__init__.py) (739) | Separate case construction, acceptance and batch scheduling. Every constructor supplies the same evidence for required checks. |
| [Bundle lifecycle](src/agent_world_studio/runtime/bundle.py) (562) | Separate writing and publication from integrity checks and scenario access. Permit efficient access to a verified subset. |
| [Episode grading](src/agent_world_studio/runtime/episode.py) and [evaluation recording](src/agent_world_studio/evaluation/recording.py) | Grade once, save the full result privately, then expose the permitted score and summary through each adapter. |

Reuse the [existing scenario and verifier types](src/agent_world_studio/scenarios.py), [initial-state checks](src/agent_world_studio/initial_state.py) and [replay engine](src/agent_world_studio/verification/replay.py). Make the following responsibilities explicit.

1. A plan states required outcomes, discoverable evidence, permission scope and starting assumptions.
2. A constructed case binds those requirements to the combined rows, communication, clock and policies.
3. A shared acceptance decision records each check, reason and supporting evidence. Revalidation runs the deterministic checks against saved inputs without paying for regeneration. Record which semantic decisions were reused.
4. An accepted case is eligible for publication. Private authoring and grading information stays outside the solver interface.
5. A run associates each attempt with its inputs, operational status, score and full private diagnostics. Cost and coverage reporting consume these records.

First freeze current behavior on small examples across all three paths. Then extract one responsibility at a time and compare logical outputs. Moving Python files changes the runtime digest. Preserve revision checks and review bundle-format changes separately. Keep known invalid cases flagged during the refactor so they cannot become permanent acceptance criteria.

## 10. Departments and custom behaviors

Keep the business process and the behavior being evaluated independently selectable. Billing can investigate, clarify or execute a dependent update. Support can perform the same kinds of reasoning under different permissions. A department name alone cannot enforce who may act.

Pilot the LR-5584 handoff using one shared trip, case, request and history. Support identifies the charge, checks for an existing request and routes it. Billing alone can settle the eligible request. Support can then report the recorded outcome. Check visibility at each step, enforce ownership on creation and update, and reject duplicate requests across departments. Reuse these checks for new behaviors before expanding the catalog.

## 11. Strengths to preserve

- Isolated SQLite and provider sessions, reset checks and scoped tools make repeatable attempts possible.
- Typed contracts, stable identities, hashed bundles and atomic publication provide a strong basis for reproducibility.
- Real provider integration tests and independent replay sessions exercise behavior that mocks would miss.
- The preservation guard and the separation of solver tools from private grading artifacts are valuable safeguards.
- Prime, Inspect and Halo share a grading core. Keep one definition of an assertion and a score across all adapters.

## 12. Recommended order

Begin with §9 and capture baseline costs from day one. Preserve §3.5 diagnostics before changing score semantics. Then work on two parallel tracks. One fixes business history, permissions, feasibility and grader controls. The other addresses bounded concurrency, restartability and cost. Require both tracks to pass before expanding publication. Calibrate diversity and pilot cross-department tasks on the validated pipeline.

The [step-by-step remediation plan](remediation-plan.md) defines the first three architecture changes, dependencies, scale milestones and acceptance tests.

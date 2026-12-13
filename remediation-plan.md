# Agent World Studio remediation plan

Start with a small architecture change that gives every generation path the same place to accept or reject a scenario. Keep scoring unchanged during that work. Then preserve reviewer evidence before tightening the graders, so reviewers can explain every changed score.

Section numbers refer to [the project review](review.md). These are proposed changes and acceptance checks. The [architecture notes](docs/architecture.md) describe the current pipeline.

## 1. Establish the shared contracts first · §§9, 11, 12

Use three separately reviewable changes. Keep the CLI, SDK, published bundle boundary, per-attempt SQLite and provider isolation, tool allowlists and offline replay intact.

Before moving affected modules, compare [PR #1](https://github.com/eredoai/agent-world-studio/pull/1/files) with the local publication changes and settle which revision will serve as the baseline. Preserve its read-field checks, rubric row-count checks, optional equivalent replay and prose normalization as distinct test cases. Record which checks happen only during authoring. Keep any change in acceptance behavior separate from moving files.

| Order | Change | Acceptance check |
| --- | --- | --- |
| 1A | Freeze small, reviewed examples for family plans, specialized behaviors and general behaviors. Start with the [integration fixtures](tests/integration/). Record plan decisions, initial state, allowed tools, replay outcomes, assertion IDs, scores and ordering. Measure generation and evaluation costs separately. | Replaying the same saved inputs twice yields the same outcomes. Record known defects separately so fixing them later is intentional. |
| 1B | Separate pure plan checks from coverage reporting and file loading in [task validation](src/agent_world_studio/generation/tasks/validation.py). Separate behavior definitions and capability selection from model calls, retries and persistence in [task generation](src/agent_world_studio/generation/tasks/). | Each plan path can run its checks on saved inputs without a model call. The same plans pass or fail for the same reasons. |
| 1C | Split [scenario orchestration](src/agent_world_studio/generation/state/__init__.py) into case construction, shared acceptance and batch scheduling. Reuse [ScenarioArtifacts and VerifierSpec](src/agent_world_studio/scenarios.py) and [replay](src/agent_world_studio/verification/replay.py). Separate writing and publishing from [bundle reading and validation](src/agent_world_studio/runtime/bundle.py). | Generation and offline revalidation invoke the same deterministic checks. Failed candidates cannot enter a published manifest. A moved bundle still opens with its matching runtime. |

Compare logical outputs across refactors. [Runtime revisions](src/agent_world_studio/artifacts.py) can change when Python files move. Keep revision checks enabled, and pair old bundles with their recorded runtime. Review any format change separately.

## 2. Preserve the evidence · §§3.4–3.5, 7, 8

After 1C, capture the complete verification result in the trusted evaluator before [episode diagnostics](src/agent_world_studio/runtime/episode.py) reduces it to flags. Keep the per-assertion boolean and binary score. For **every passed and failed assertion**, retain its ID, expected value, observed value, evidence and, when judged, the judge’s explanation. For [semantic checks](src/agent_world_studio/verification/general.py), preserve the actual evaluated text and selected facts alongside any digest. Record the judge model, revision and settings. Pin an independent judge for comparisons and label any deliberate self-judging.

Bind each record to company, bundle and runtime revisions, scenario, run and attempt. Write it atomically to private run storage. Expose it on demand in the [review dashboard](src/agent_world_studio/dashboard/). Keep it out of solver tools, prompts, feedback and shared exports. Show stale heartbeats, final status after polling stops, grade errors and missing diagnostics separately.

**Acceptance check.** Run the same passing, failing and interrupted attempts through Prime, Inspect and Halo. Compare the saved assertion inventory to the grader output. Confirm a solver cannot retrieve a distinctive private value. A completed no-op scores zero. An interrupted grade stays unscored.

## 3. Make the starting world credible · §§1.1, 2

1. Require applicable policies and [starting conditions](src/agent_world_studio/initial_state.py) on general plans. Validate the combined shared and case records. Reject mandatory creation when a pending, approved or settled adjustment already covers the same trip and charge type under the taxi policy. Use LR-5584 as the first regression case.
2. Build a timestamped sequence of business events before rendering [shared data](src/agent_world_studio/generation/state/company_data.py) or [case communication](src/agent_world_studio/generation/state/general.py). Bind messages to durable record and event IDs. Resolve local aliases. Extend [chronology checks](src/agent_world_studio/chronology.py) with event-specific ordering, a fixed clock and explicit time zones. Distinguish an allegation from a confirmed fact. Validate shared history once per revision and recheck links affected by each case. See [the timeline research in §2.1](review.md#21-a-historical-window-cannot-establish-causality).
3. Enforce role, operation, field, allowed value and status transition at [runtime](src/agent_world_studio/runtime/domain_tools.py), including creation. Check Gmail folder and read state, Slack thread counts and visible references using real provider tools.

**Acceptance check.** A March complaint about a February cancellation and charge for an April booking can pass. A March company confirmation of an April fee capture must fail. Missing event times must produce a specific review finding. Cover midnight boundaries, unresolved aliases, duplicate requests, unauthorized settlement and valid billing actions. Check both generated and reloaded seeds.

## 4. Validate the task and grader independently · §§1.2–1.5, 3.1–3.3, 4.5, 8

After steps 2–3, add these checks in order, cheapest first.

1. Trace each requested outcome to an assertion and each asserted constraint to instructions, accessible evidence or policy. Extend PR #1 by checking the identity of selected evidence and how the solver can discover lookup keys. Test one wrong row with the right count. Separate required effects, explicit process requirements and final communication. Check allowed writes by record and field, including values on inserted rows. Define query cardinality and missing-text behavior. Exercise HTML-only email, empty and multi-row queries, and judge failures.
2. Extend [replay controls](src/agent_world_studio/verification/replay.py) and the [general case prompt](src/agent_world_studio/generation/state/prompts/general_case.jinja2). Omit one required outcome at a time, add an unrelated write where possible and try an equivalent successful answer. Include withheld confirmation, any-one clarification, arbitrary wording and hidden deadlines.
3. Give an independent reviewer the instruction, tool schemas, initial state and policies. Withhold the reference and grader until its assessment is recorded. Require a verdict (supported, ambiguous, blocked or uncertain), evidence and tool paths for each obligation, missing facts or permissions, and a repair recommendation. Then compare with the private solution. Route conflicts to repair or human review.
4. Sample cases for a separate blind execution using only solver-visible inputs. A reviewer can see facts the solver cannot reach. A successful public trace demonstrates a route. One failed solver attempt leaves feasibility open.

**Acceptance check.** A human-reviewed set includes valid alternatives, impossible lookups, extra writes and malformed graders. Report false accepts and false rejects by behavior. Keep operational failures separate from incorrect attempts.

## 5. Scale in parallel after step 2 · §§5, 7, 12

Measure from step 1A. Before increasing volume, set limits for total spend, cost per accepted case and graded attempt, in-flight requests, and retries. Account for rejected drafts, control replays and semantic decisions. Stop issuing new calls at the spending limit, drain active work and checkpoint partial results.

| Milestone | Work and release condition |
| --- | --- |
| 100 cases | Measure calls, tokens and cost per accepted case, cost per graded attempt, retries, throughput, p95 latency, peak memory and bytes read/written. Include replays, independent review and evidence storage. Set budgets from these measurements before increasing concurrency. |
| 1,000 cases | Checkpoint completed candidates and attempts by immutable input revisions and stable IDs. Resume only matching work. Replace batch barriers with bounded queues and separate model, replay and provider limits. Preserve deterministic output order. Move blocking [judge](src/agent_world_studio/verification/judge.py) and Halo waits off event loops while keeping SQLite sessions on their owning thread. Align [worker timeouts](environments/agent_world_studio_taskset/agent_world_studio_taskset/worker.py) with episode, grading and teardown deadlines. Inject slow calls, cancellation and worker loss. Verify progress and cleanup. |
| Several thousand cases | Load selected scenarios on demand after verifying their hashes. Retain full inventory verification at publication. Profile repeated background prompts, snapshots, provider copies and traces before reducing them. Verify aggregate queries still see every candidate and concurrent attempts remain isolated. Compare costs and throughput for repeated attempts by multiple solvers as well as single attempts. |

Use recorded responses for repeatable load tests and a budgeted live sample for provider limits and real costs. Compare resumed and uninterrupted inventories for gaps, duplicates and score changes. Block expansion if cost exceeds budget, private evidence goes missing or state crosses attempts.

## 6. Control coverage and release quality · §§4.1–4.4, 6, 7, 10

After step 4, track requested, proposed, accepted and published counts per behavior. Allocate seeded quotas, detect duplicates across families before publication and retry only the affected slots. Compare ordered operations, dependencies and decision points. Run the [diversity experiment](future.md) on matched seeds. Estimate difficulty from search space, distractors, decisions, dependencies and cross-app work, then calibrate against held-out solver results.

Before large releases, require company-qualified selection for ambiguous IDs, verify tool-name mappings across adapters, record provider, adapter, lockfile, Python, SQLite and runner settings, and replay with the target runtime before [publication](src/agent_world_studio/publication/). Exercise the [release checks](tests/release/) in CI. Reject wrong revisions, tampered inputs and ambiguous selections. Publish a coverage and rejection report.

Finally pilot one cross-department workflow with shared records, explicit ownership and a support-to-billing handoff. Confirm that support can request action, billing can settle it, and both see the same timeline. Expand custom behaviors only after the pilot passes the same review, replay and cost checks.

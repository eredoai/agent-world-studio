# Stage 02 — Task and Task Family Generation

**Project:** Agent World Studio | **Prerequisite:** Validated world from the Stage 01 first-provider milestone | **Output:** Validated task plans and verifier intents, bound to an immutable world revision

## 1. Objective and scope

Generate task families and plans using the capabilities of a validated world. The generator also accepts compatible, manually authored worlds.

- A **task family spec** describes a reusable workflow and what can vary across tasks. In the billing dispute family, refund approval can be granted or pending.
- A **task plan** describes one case from that family. It specifies the starting conditions, the agent's assignment, and the expected outcome. In the pending-approval plan below, the agent should send the customer an update without promising a refund.

Stage 03 turns the plan into a runnable scenario with a specific customer, order, chat evidence, and verifier. [Stage 03 specification](03-task-conditioned-state.md)

## 2. Input and output contracts

Inputs:

- Stage 01 world with runtime status `passed` and `reviewed_permissions_revision` matching its `world_revision`. It supplies company policies, entity schemas in `domain_model.json`, provider seed contracts in `services.json`, and the reviewed tool catalog in `tools.json`.
- Optional task-generation configuration: number of families and plans, targeted workflows/capabilities, generation model override and deterministic seed.
- Verified business and provider capabilities for seeding, inspection, and execution. The pinned catalog identifies the tools available to the agent.

Give the generator only the schema fragments, capability summaries, and company context relevant to the task. Reserve seeding, reset, raw state inspection, and grading for trusted code.

Output (separate task-plan bundle):

```text
outputs/task-plans/atlas_logistics-v1/
  manifest.json
  tasks.json
  validation_report.json
```

`manifest.json` contains kind `task_plans`, format version, referenced world ID and content hash, model/prompt versions, generation config (sanitized), file hashes, and validation status. The output must not edit Stage 01 artifacts.

### 2.1 Families and plans in `tasks.json`

Each entry in `families` stores a `TaskFamilySpec` with its `TaskPlan` entries under `plans`. The enclosing family supplies the family ID. Family IDs and plan IDs are each unique within the bundle.

```json
{
  "families": [
    {
      "id": "billing_dispute_followup",
      "description": "Find the disputed order, check the approval evidence, and send a policy-compliant response.",
      "business_process_id": "invoice_processing",
      "required_services": ["company_email", "company_chat"],
      "required_entities": ["customers", "orders"],
      "required_capabilities": ["get order", "read relevant email", "read relevant discussion", "send email"],
      "reasoning_dimensions": ["cross_service_retrieval", "conditional_reasoning"],
      "parameter_definitions": [
        {"name": "dispute_count", "type": "integer", "min": 1, "max": 3},
        {"name": "approval_status", "type": "category", "values": ["approved", "pending"]}
      ],
      "state_requirement_templates": ["unresolved_dispute", "approval_evidence"],
      "outcome_intents": ["appropriate_customer_response", "preserve_unrelated_messages"],
      "plans": [
        {
          "id": "billing_dispute_001",
          "instruction_template": "Review the billing dispute from {{ customer_name }} for order {{ order_id }} and respond according to the available approval evidence.",
          "bindings_required": ["customer_name", "order_id"],
          "policy_ids": ["refund_approval"],
          "target_capabilities": ["cross_service_retrieval", "policy_reasoning"],
          "difficulty_target": "medium",
          "initial_conditions": [
            {"type": "record_present", "entity": "customers", "role": "customer"},
            {"type": "record_present", "entity": "orders", "role": "order", "references": {"customer_id": "customer"}},
            {"type": "evidence_present", "service_id": "company_chat", "role": "approval", "order_role": "order", "status": "pending"}
          ],
          "required_tool_ids": ["orders.get", "company_email.search", "<discovered chat-read tool>", "<discovered email-send tool>"],
          "outcome_intents": [
            {"type": "response_sent", "recipient_role": "customer", "constraint": "Send an update without promising a refund while approval is pending."},
            {"type": "unchanged", "scope": "unrelated_records"}
          ],
          "status": "planned"
        }
      ]
    }
  ]
}
```

Map required capabilities to tool IDs. Check that the world can represent the required records and relationships, the adapter can seed the evidence, and the verifier can inspect the outcome.

Plans refer to records and evidence by role, such as `customer` and `approval`. Stage 03 binds those roles to actual records and fills in the instruction template.

Use concrete tool IDs and typed requirement payloads. Start with the types needed by two or three workflows and reject unknown types. Mark outcomes as unverified until a deterministic evaluator can score them in Stage 03.

List required policies in `policy_ids` and resolve them against the referenced world's `company.json`. Reject plans with missing policies. For each scored policy, specify how the agent gets the rule through instructions or tools.

## 3. Generation workflow

1. Summarize the world's capabilities. Use the LLM to propose families, then plans with goals, constraints, required evidence, and expected outcomes.
2. Check entity and field references, requirement types, and approved tool inputs and outputs in code. If a tool lacks an output schema, verify the fields it returns. Reject plans that need unavailable actions or facts and report the reason. Stage 03 runs a solution with the approved tools.
3. Record a readable task signature using the family, tools, goal structure, and conditions. Report exact duplicates and flag near-duplicates for review. Count a variant toward structural coverage only when it changes the reasoning or actions required. Let the world's capabilities determine the mix of tasks.
4. Save the task-plan bundle.

Each proposed family must be able to use every service it requires through the reviewed catalog. The validation report names configured services without supported task-generation operations and reports which available services appear in no accepted plan.

The plan choice may include subsequent writes in `then`. The compiler binds each step to starting facts and includes the public instructions and locators for every destination. A record creation can copy typed fields and references. Gmail and Slack operations use the selected service's approved schema. Numeric sources support addition, subtraction and multiplication, with the result rendered as a plain decimal. A workflow may use one variant-dependent decision. The negative replay can perform the other required writes correctly and still fail the task.

## 4. Interface and ownership

The task generator reads model settings from the `generation` section of the workflow TOML and task sampling settings from `tasks`.

```python
import asyncio
from agent_world_studio import generate_tasks

plans_path = asyncio.run(
    generate_tasks(
        world_path="outputs/worlds/atlas_logistics",
        config="configs/examples/atlas.toml",
        output_dir="outputs/task-plans/atlas_logistics-v1",
    )
)
```

```bash
uv run --locked --extra automationbench --extra generation agws generate-tasks --world outputs/worlds/atlas_logistics \
  --config configs/examples/atlas.toml --output outputs/task-plans/atlas_logistics-v1
uv run --locked --extra automationbench agws validate-tasks --world outputs/worlds/atlas_logistics \
  --plans outputs/task-plans/atlas_logistics-v1
```

`generation/tasks/` owns family and plan generation. Common contracts own serialized types. Validation uses the world domain model, approved tool catalog, and provider capability metadata. Tool behavior remains in the Stage 01 runtime.

Use the shared renderer and structured-output LLM client with bounded repair. In `generation/tasks/prompts/`, both operations use `system.md`. Family generation renders `families.jinja2` and plan generation renders `plans.jinja2`.

## 5. Implementation checkpoints

| Checkpoint | Deliverable | Independently checkable result |
|---|---|---|
| T0 | Two or three manually authored family/plan fixtures, schema models | Valid plans load. Duplicate IDs, invalid tool IDs, missing policies, unknown condition types, and broken world references fail clearly. |
| T1 | World capability summary and feasibility checks | Plans requiring absent tools, unavailable fields, or unsupported seed requirements fail with a named capability gap. |
| T2 | Structured LLM family generator and plan generator | Mocked response tests; persisted artifacts from a live run on one validated world. |
| T3 | Coverage, deduplication and reporting | Family counts, capability coverage and duplication evidence; inspect representative plans manually. |
| T4 | SDK/CLI and saved-output reload | Plans reload with generation endpoint disabled; input world hashes unchanged. |

## 6. Exit gate

- Produce at least five distinct families and at least two plans per family on a suitable world, or explicitly report capability limitations and adjust the target with approval. Include a task with an observable state change and a task with a conditional branch. Where tool coverage allows, include a task that uses both business and provider tools.
- Every accepted plan references a real world revision, available tools and supported state requirement types; unsupported plans are rejected, not silently discarded.
- Separate agent instruction templates from private outcome intents and future binding data. No hidden answer or privileged operation is intentionally placed in the prompt.
- Produce a validation report and representative manual review demonstrating structural variation, not merely parameter changes. Report the number of attempted, accepted and rejected plans and why.
- Provide runnable tests and documented commands. Record which claims are static checks only: **solvability and verifier soundness are not certified at Stage 02**.

## 7. Non-goals and handoff

Stage 03 consumes the validated world and plans, generates concrete business rows and native app seed payloads, binds the symbolic roles, renders the task, and compiles testable verifier conditions.

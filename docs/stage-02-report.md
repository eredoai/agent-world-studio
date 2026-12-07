# Task planning and validation

The planning stage reads one runtime-validated world with an exact permission review. It writes a separate task-plan bundle. The saved world revision, model settings, sampling seed, prompt revisions and file hashes are in the task-plan manifest.

## Contracts and checks

| Checkpoint | Evidence |
|---|---|
| T0. Authored contracts | The [Atlas fixtures](../tests/fixtures/task_plans/atlas_logistics/tasks.json) exercise a conditional dispatch-note update and a customer email. The [shared integration fixture](../tests/conftest.py) also binds an authored original-thread policy to a reply task. |
| T1. Static feasibility | Each accepted operation resolves to scoped tools in the reviewed catalog. The validator checks readable fields, writable fields, reference targets, seed contracts, branch types, email recipients, approved policy enforcement and public bindings. [Validation](../src/agent_world_studio/generation/tasks/validation.py) |
| T2. Structured generation | A configured model proposes families and chooses operations, sources, conditions and optional lookups from each family's menu. Trusted code derives the required tool IDs and public locators. Each rejected proposal has a reason. Accepted work survives exhaustion of a different plan slot. [Generator](../src/agent_world_studio/generation/tasks/generate.py) |
| T3. Coverage | The report groups plans by required reads, writes, branch structure and the records or services supplying their inputs. Renaming roles, changing branch literals, and adding unused records preserve the workflow signature. |
| T4. Reload from saved inputs | `agws validate-tasks` checks world linkage, file hashes, saved counts and signatures, then reruns static feasibility. It can reload the plans with generation credentials removed. Stage 03 provides the replay and scoring evidence. |

The supported email operations are a new message and, on AutomationBench, a reply in the original thread. A plan can allow read-only lookups in addition to its required tools. A reply-only task omits new-message composition. Supported field updates copy a discovered text value into an approved writable field. An explicit equality test can select between two sources. Scored policy support currently covers the authored `reply_in_original_thread` rule.

## Live Atlas Logistics review

The local `gpt-5.6-luna` endpoint at `http://127.0.0.1:18001/v1` produced ten accepted plans from ten plan proposals, with seed 42. All five families have two plans. The structural comparison found five different workflows and flagged each within-family pair as a near-duplicate. Eight plans use a conditional branch. The final accepted sample has zero rejected proposals. The invalid-proposal and partial-output paths are covered by the fixed-response tests.

| Family | Observable work in its accepted plans |
|---|---|
| `gmail_evidence_delivery_note` | Read the order status, select one of two Gmail messages, and copy the selected body into the order's delivery notes. |
| `threaded_customer_status_reply` | Read the order and original Gmail message, select the destination or order number using the order status, and reply in the existing thread. The second plan exposes only the order get, message get and reply tools. The first allows two additional lookups. Neither plan exposes new-message composition. |
| `invoice_status_email_value` | Read the invoice status, choose between two Gmail messages, look up the customer's email address, and send the selected body to that address. |
| `slack_or_order_text_email` | Read the order status and customer address, select the applicable Slack message, and send its text as a new email. |
| `slack_shipment_note_capture` | Read Slack channel history and copy the message into the order's delivery notes. Shipment lookup is available as an optional tool. |

The invoice family's proposed reasoning dimensions mention choosing a due date or invoice number. Its accepted plans select between Gmail message bodies. The Slack email family proposes a choice between Slack text and order text. Its accepted plans use order status to choose between two Slack messages. Family descriptions and target labels describe the proposal. The instructions, required tools and typed outcomes describe the accepted assignment.

Across ten plans, the eight distinct required tools were Gmail message get (6 plans), order get (6), order delivery-note update (4), Gmail new-message send (4), customer get (4), Slack channel history (4), Gmail reply (2) and invoice get (2). These counts measure which operations the saved plans require. Stage 03 reports the results of executing them.

The source world was `outputs/stage-03-review/atlas_reviewed/`, revision `de28882f23bb139e572f8e567a2aea38556640cf0d6e9bf5c5880abec8b8bc17`, with a matching permission review. The saved plans are in `outputs/stage-03-review/task-plans/atlas_final/`, revision `28b97bfbf98643c076a760bdcfd527170095d90c03618096a1de51464315ff22`. The manifest records the prompt revisions and individual file hashes. These generated files are local, ignored output.

## Reproducible checks

The provider tests use real seeded AutomationBench and env0 sessions to confirm the email body, sender and Slack message fields consumed by plans. A separate test invokes an approved reply tool, checks the recipient and native thread, and confirms that the same session rejects the new-message tool.

```sh
uv run --locked --extra generation --extra automationbench --extra env0 pytest -q \
  tests/unit/test_task_plans.py tests/integration/test_task_plan_capabilities.py
```

The development checkout passed all 12 tests using its installed environment with `uv run --no-sync`.

To regenerate from the reviewed world with the live review's model settings, choose a fresh output directory and run:

```sh
uv run --locked --extra generation --extra automationbench agws generate-tasks \
  --world outputs/stage-03-review/atlas_reviewed \
  --config outputs/stage-03-review/config/logistics.yaml \
  --output outputs/task-plans/atlas-repeat
```

The following check passed on the saved live bundle with the generation credential removed. It returned `status=passed`, `families=5` and `plans=10`.

```sh
env -u GENERATION_API_KEY uv run --no-sync agws validate-tasks \
  --world outputs/stage-03-review/atlas_reviewed \
  --plans outputs/stage-03-review/task-plans/atlas_final
```

# Replay expectations

[The regression test](../../integration/test_replay_baseline.py) builds bundles with authored inputs and AutomationBench. It compares the saved report and two independent offline replays against these files. Review changes to the expected records and outcomes separately from changes to the generator.

| File | Inputs and expected behavior | Rejected change to the first plan |
| --- | --- | --- |
| [Family](family.json) | [Atlas plans](../task_plans/atlas_logistics/tasks.json) and [dispatch responses](../../scenario_fixtures.py) exercise both branches of note selection, a status email and a policy-bound reply. | Remove the tool that updates the note. |
| [Specialized](specialized.json) | [Sales responses](../../enterprise_sales.py) exercise a stage lookup, a 25 × $120 quote and a reply to the latest matching Berlin request. | Remove access to the opportunity stage. |
| [General](general.json) | [Sales responses](../../enterprise_sales.py) exercise an evidence-based summary and a second email containing the first email's actual ID. | Hide the only public lookup key for a by-ID tool. |

The digest covers the entire observable initial session, including distractors and provider state. The listed records show the bound facts. A replay's `failed` list names every failed assertion in evaluation order. The remaining assertions must pass. New outgoing message IDs vary between sessions. Offline semantic replay uses saved decisions for identical inputs.

## Known limitations

The dependent-email example adds a third delivery to an unrelated address in its preservation control. Only `unrelated_state` should fail. The scripted summary judge checks for the presence of three values and cannot establish the quality of a paraphrase. Taxi case `create_record_019-v001` requires a duplicate adjustment for LR-5584 and is excluded from these positive examples.

## Measurement boundary

The baseline combines the local publication revision `a17abe0` with the read, rubric, alternate action and prose checks from PR #1 at `2fdc413`. It includes the local sent-message rubric targets. Runtime digests identify the exact Python sources and must match within a run. The fixtures compare logical outputs across source revisions.

Run `uv run --no-sync python tests/release/measure_baseline.py` with the generation and AutomationBench dependencies installed. Generation includes the world, planning, authoring and control replays. Evaluation starts with the loaded bundle and executes one scripted reference per scenario in a new session. The recorded responses use no paid endpoint. Prompt bytes measure input volume. Live token counts and billing require separate measurements.

| Sales workflow | Accepted | Generation requests | Prompt bytes | Control replays | Generation time | Evaluation attempts | Tool calls | Evaluation judge calls | Evaluation time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Specialized | 3 | 14 | 115,690 | 14 | 558 ms | 3 | 9 | 0 | 9 ms |
| General | 2 | 13 | 187,636 | 6 | 85 ms | 2 | 4 | 1 | 6 ms |

Times are one local observation, including first-use startup in the specialized run. Neither sample had a rejection. Two of the general generation requests were semantic decisions for control replays.

## Offline load check

Run `uv run --no-sync python tests/release/measure_100.py` with the local Inspect, Verifiers, generation and AutomationBench dependencies. It generates 50 summaries and 50 dependent deliveries, executes them through Inspect on loopback, and reads every private grade. A second run injects one malformed draft and one HTTP 429 from the judge. The test compares ordered scenario IDs, initial state revisions, scores and assertion flags across runs. The scripted solver deliberately submits the wrong answer or write on every fifth case.

| Local measurement | Clean | With retries |
| --- | ---: | ---: |
| Generation calls per accepted case | 3.57 | 3.58 |
| Generation cases per second | 32.71 | 39.63 |
| Case construction p95 | 25.71 ms | 22.54 ms |
| Solver and judge calls per attempt | 3.50 | 3.51 |
| Attempts per second | 28.98 | 35.32 |
| Graded attempt p95 | 32.94 ms | 31.83 ms |
| Private grade bytes | 349,055 | 349,055 |

Both runs yielded the same 80 passes and 20 failures. Peak process RSS was 346,243,072 bytes across the two runs. Times are individual observations in a shared process and include warm-up effects. The inventory digest was `e0d1e787a66bc8f53967fa94cd5cd6df3a49e2d6c8d48ce152fa95f920515063` on Studio runtime `18ee4e78a53df0dbcb558014b1d34be1c32e1a1c991d0f97182c44a22888e292`.

[Sample review](../../release/review_sales.py) checks public locators and destinations or evidence scope on five cases per behavior, then solves them using just the public instructions and tool results. All ten scored 1 in each run. These fixture-specific scripts do not assess arbitrary business requests or establish human agreement. The measurements use one worker, recorded generation responses and no paid calls. This workload cannot measure real provider tokens, costs or limits.

## Restart and review

Run `uv run --no-sync python tests/release/check_restart.py /path/to/new-private-directory` with the same dependencies. It compares a clean run against generation interrupted after 40 accepted candidates and evaluation interrupted during the eleventh summary grade. The resumed run must reuse all 60 saved grades byte for byte and send solver calls only for the other 40 cases. The report separates calls from interrupted attempts, including any next sample cancelled before dispatch. All 100 ordered IDs, states, scores and assertion flags must match the clean inventory.

The directory contains `restart.json` and ten private [human review packets](../../../docs/attempt-review.md) selected by variant number, five per behavior. The report leaves error rates undefined until human labels are available.

## Larger recorded workloads

Use fresh private directories with the commands below. Both checks use the same two Sales behaviors and the local scripted endpoint. They do not call a paid provider.

```sh
uv run --no-sync python tests/release/check_restart.py --cases 1000 /path/to/restart
uv run --no-sync python tests/release/check_scale.py /path/to/scale
```

The 1,000-case check interrupts generation after 400 candidates and the judge after 600 completed grades. Compare `clean.json` with `restart.json`. The sample includes one scripted review and public-only attempt per ten cases.

The 3,000-case check fully loads the published inventory, then selects 50 cases per behavior by variant number. It compares the selected artifacts with their full-load counterparts and counts all rows in the attempt database. To reuse an existing fixture with a fresh results directory, supply `--bundle /path/to/scale/run/bundles/default`.

Two runs each of the reference and no-op solvers use the same 100-case selection and two concurrent samples. Each reference run must issue 300 solver and 50 judge requests. Each no-op run must issue 100 solver and 50 judge requests. The local server checks individual turns for duplicate requests. The run summaries in `scale.json` record throughput and private grade storage. The [difficulty report](../../../docs/difficulty.md) in `scripted_rates.json` checks aggregation and evidence integrity. These scripted controls have known answers and cannot establish difficulty for a live solver.

### Recorded observations

On Studio runtime `0554f524419213be06fa1ce21d658428e74ba3b6e23e70ce19351cc068290c58`, the clean and resumed 1,000-case runs produced identical ordered results, including 800 passes and 200 deliberate failures. The clean run generated 38.24 cases per second and graded 33.07 attempts per second. Recovery reused 400 candidates and 600 byte-identical grades. The interrupted grade added two solver requests and one judge request across the run. Both runs saved 3,492,960 bytes of private evidence.

Loading all 3,000 cases took 3.338 seconds. Loading the same bundle with 100 selected cases took 0.132 seconds. The two reference runs graded 30.51 and 35.46 attempts per second and passed all 200 attempts. The two no-op runs graded 57.46 and 54.43 attempts per second and passed none. The four runs had no duplicate solver requests or missing grades. These are individual local observations with the full load timed first.

## Legacy grader checks

`uv run --no-sync python tests/release/check_legacy_graders.py /path/to/private-report` uses the pinned Taxi and Sales Electronics bundles under `outputs/`. It checks 15 paired attempts covering clarification options, equivalent wording, deadline spelling, duplicate checks and an omitted confirmation. The expected scores document grading errors in those exact saved bundles. Replacing a private email search term with a public phrase changes the demonstration only in memory. Each output contains private assertions, SQL and receipts.

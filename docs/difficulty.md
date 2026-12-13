# Check difficulty against held-out attempts

Choose a held-out set and a minimum number of distinct scenarios per group **before** viewing solver results or tuning the generator. Save a private JSON file with the following fields. The [report script](../tests/release/calibrate_difficulty.py) verifies the declared inventory. Keeping the set independent of development work is the operator's responsibility.

| Field | Source |
| --- | --- |
| `company` | The company ID in the bundle’s `world/company.json` |
| `bundle_revision` | The digest in `manifest.json` |
| `scenario_ids` | A nonempty list of unique held-out IDs from that manifest |
| `minimum_cases` | A positive integer chosen for this study |

Run each solver on every held-out scenario under matching settings. Use an independent judge for semantic comparisons. Supply the final directory of each logical evaluation once, including interrupted runs. The offline report reads the private grades and progress records on the trusted machine.

```sh
uv run --no-sync python tests/release/calibrate_difficulty.py \
  --bundle "$bundle" --holdout "$holdout" "$run_one" "$run_two"
```

The report groups repeated runs by solver and recorded settings. Compare solvers only within the same holdout and `comparison_settings_sha256`. This digest covers the solver endpoint, backend, harness, sampling, limits, judge, runtime and runner environment. Model names alone cannot establish an immutable provider revision. Check `self_judged` before making a comparison. Extra scenarios outside the holdout do not contribute.

Each feature has a separate table. Read `success_rate` as verified passes divided by attempts. A rate is `null` if a runner identity is incomplete, any expected grade or its private evidence is missing, a selected attempt failed operationally, or too few distinct cases have grades. Repeats never increase the distinct-case count. The `runs` field records overall status separately. A failure outside the held-out selection does not invalidate a verified grade. Fewer than two entries in `targets_with_rates` leaves no basis to compare difficulty targets.

The features describe the saved reference route. Explicit dependencies count calls that consume earlier results via `$result`. A typed plan may inline values instead. Search-space indicators count rows in touched tables and messages in used apps. Unbound rows lack a seeded role binding. Some can be relevant, so this count cannot establish how many plausible distractors the solver faced. General cases without declared conditions or calculations use `unknown`. These descriptive rates do not fit a prediction model or change published labels.

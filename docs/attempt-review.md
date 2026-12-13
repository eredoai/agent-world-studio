# Review recorded attempts

Use [AttemptReviews](../src/agent_world_studio/verification/review_metrics.py) in a trusted workspace after an evaluation has stopped. Use the final directory for a resumed run so each attempt is counted once. The original bundle may have moved. Its revision, company and assertion inventory must match the run.

Choose the sample before opening the grades. Include valid alternatives, unreachable lookups, extra writes and malformed graders. A reviewer should assess each attempt against the instruction, available evidence and permissions before seeing any score, reference, verifier or judge decision. The packet includes successful tool calls and the final answer. Its `reviewer_only` section includes private starting state, policies and grants. Mark an attempt `uncertain` if these records cannot establish whether the solver satisfied the instruction. Use [scenario review](workflows.md#review-a-scenario-independently) to investigate feasibility separately.

Run the following in a private Python session started with `uv run python`. Set the two paths to your evaluation directory and bundle. Keep packets, identities, labels and rationales private. The example saves each decision as it is made.

```python
from pathlib import Path

from agent_world_studio.artifacts import write_json
from agent_world_studio.verification.review_metrics import AttemptReviews, HumanLabel

run = Path("path/to/evaluation")
reviews = AttemptReviews(run, bundle_path=Path("path/to/bundle"))
folder = run / "private" / "human_labels"
folder.mkdir(mode=0o700, exist_ok=True)
reviewer = input("Reviewer ID > ")
for packet in reviews.packets():
    path = folder / f"{packet.identity.scenario_id}.json"
    if path.exists():
        continue
    print(packet.model_dump_json(indent=2))
    verdict = input("correct / incorrect / uncertain / skip > ")
    if verdict != "skip":
        label = HumanLabel(
            identity=packet.identity, reviewer=reviewer, verdict=verdict,
            rationale=input("Evidence for this decision > "),
        )
        write_json(path, label)

labels = [HumanLabel.model_validate_json(p.read_bytes()) for p in folder.glob("*.json")]
print(reviews.report(labels).model_dump_json(indent=2))
```

One adjudicated label is allowed per attempt. A changed private grade, mismatched attempt or duplicate decision invalidates the comparison. Each behavior has its own counts. Plans without a behavior appear separately under `by_family`.

* The false accept rate divides passing grades on human-incorrect attempts by all graded, human-incorrect attempts with verified evidence.
* The false reject rate divides failing grades on human-correct attempts by all graded, human-correct attempts with verified evidence.
* A zero denominator produces `null`. Operational failures, ungraded selections, missing private evidence, unlabeled attempts and uncertain decisions have separate counts and contribute to neither denominator. A run-level failure is flagged even if some individual grades remain usable.

The rates describe the reviewed sample only. No model calls or changes to recorded scores occur during this review.

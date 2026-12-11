"""Run from a published checkout using its locked CPython 3.13 environment."""

import json
import sys
from pathlib import Path

import check_sales_bench as sales


def check_published_sales() -> None:
    sales.CLI = [sys.executable, "companies/fieldstone_sales/eval.py"]
    sales.test_published_catalog_and_seed()
    sales.test_mcp_reads_writes_and_isolates_two_attempts()
    result = sales.output("controls")
    references = 0
    negatives = 0
    for attempts in result["controls"].values():
        assert {a["case"] for a in attempts} == {
            "reference",
            "no_op",
            "wrong_outcome",
            "unrelated_mutation",
        }
        for attempt in attempts:
            assert attempt["assertions"]
            if attempt["case"] == "reference":
                assert attempt["score"] == 1 and all(
                    a["passed"] for a in attempt["assertions"]
                )
                references += 1
            else:
                assert attempt["score"] == 0 and not all(
                    a["passed"] for a in attempt["assertions"]
                )
                negatives += 1
    assert (references, negatives) == (20, 60)
    assert (
        json.loads((Path(result["directory"]) / "controls.json").read_bytes()) == result
    )
    print(
        "Sales catalog, seeded data and two isolated MCP clients passed. 20 references scored 1 and 60 negative controls scored 0."
    )


if __name__ == "__main__":
    check_published_sales()

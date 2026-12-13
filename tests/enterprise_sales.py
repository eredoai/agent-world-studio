"""Authored responses for the enterprise Sales generation controls."""

import json
import re
from pathlib import Path

FIXTURES = Path(__file__).with_name("fixtures") / "enterprise_sales"
WORLD = json.loads((FIXTURES / "world_responses.json").read_text())
BUYER = "mara@bertram.example"
SALES = "lee@meridian.example"
MONDAY = "2025-04-07T08:15:12Z"
WEDNESDAY = "2025-04-09T15:27:43Z"
THURSDAY = "2025-04-10T08:03:01Z"
ACK = "We received your revised request."


def plan_response(kind: str) -> dict:
    common = {"business_process_id": "quote", "service_id": "buyer_mail"}
    if kind == "search":
        return common | {
            "goal": "Acknowledge the buyer's latest request for the specified site.",
            "public_clues": "The buyer's address and the site name in the subject.",
            "starting_facts": "Two requests for Berlin in different threads, plus a newer Paris request from the same buyer.",
            "success_condition": "An acknowledgement reaches the latest matching thread.",
            "subject_entity": "contacts",
            "reply_text": ACK,
        }
    send = common | {
        "recipient_field": "contacts.email",
        "public_clues": "The opportunity and its primary contact.",
    }
    if kind == "direct_lookup":
        return send | {
            "goal": "Email the primary contact the current stage of the opportunity.",
            "starting_facts": "An opportunity with a populated stage and a contact address.",
            "success_condition": "The contact receives the current stage by email.",
            "value_field": "opportunities.stage",
        }
    assert kind == "calculate"
    return send | {
        "goal": "Email the primary contact the annual quote for all requested seats.",
        "starting_facts": "The opportunity specifies a seat count and an approved annual price in dollars per seat.",
        "success_condition": "The buyer receives the product of seats and annual price.",
        "value_field": "opportunities.seats",
        "operation": "multiply",
        "operand_field": "opportunities.unit_price",
    }


def company_data() -> dict:
    events = [
        {
            "app": "gmail",
            "at": f"2025-03-20T09:{index:02}:00Z",
            "sender": SALES,
            "recipient": BUYER,
            "subject": f"Acceptance checklist item {index + 1}",
            "thread": "acceptance-checklist",
            "text": f"Our desk has received supporting document {index + 1}.",
        }
        for index in range(38)
    ]
    for site, stamp in [("Berlin", MONDAY), ("Paris", THURSDAY)]:
        events.append(
            {
                "app": "gmail",
                "at": stamp,
                "sender": BUYER,
                "recipient": SALES,
                "subject": f"{site} request",
                "thread": f"{site.lower()}-original",
                "text": f"Please send the renewal terms for our {site} site.",
            }
        )
    return {
        "customers": [
            {"key": "mara", "first_name": "Mara", "last_name": "Chen", "email": BUYER}
        ],
        "employees": [
            {"key": "lee", "first_name": "Lee", "last_name": "Ford", "email": SALES}
        ],
        "records": {
            "opportunities": {
                "berlin": {
                    "buyer": "mara",
                    "stage": "Approved",
                    "seats": 25,
                    "unit_price": 120,
                }
            },
            "contacts": {"mara": {"name": "Mara Chen", "email": BUYER}},
        },
        "events": events,
    }


def case_population(kind: str, rows: dict) -> dict:
    bindings = {"contacts": rows["contacts"][0]["id"]}
    if kind != "search":
        bindings["opportunities"] = rows["opportunities"][0]["id"]
        return {"record_bindings": bindings}
    return {
        "record_bindings": bindings,
        "search": {"sender": BUYER, "subject_contains": "Berlin"},
        "new_messages": [
            {
                "key": "berlin-revision",
                "sender": BUYER,
                "recipient": SALES,
                "subject": "Berlin revised request",
                "text": "Please use the revised Berlin seat commitment for the renewal.",
                "at": WEDNESDAY,
            }
        ],
    }


class SalesGenerator:
    def __init__(self) -> None:
        self.company_data_calls = 0

    async def generate(self, *, response_model, validation_context=None, **kwargs):
        schema = response_model.__name__
        if schema in WORLD:
            data = WORLD[schema]
        elif schema == "BehaviorProposal":
            data = plan_response(validation_context.behavior.kind)
        elif schema == "GeneralBehaviorProposal":
            data = general_plan(validation_context.behavior.id)
        elif schema == "GeneralPopulation":
            data = general_population(
                validation_context.plan.behavior_id,
                validation_context.background.domain_rows,
            )
        elif schema == "GeneralCase":
            (record_id,) = validation_context.references["roles"].values()
            data = general_case(validation_context.plan.behavior_id, record_id)
        elif schema == "RubricDecision":
            data = grade_summary(json.loads(kwargs["user_prompt"]))
        elif schema == "CompanyData":
            self.company_data_calls += 1
            data = company_data()
        elif schema == "CasePopulation":
            data = case_population(
                validation_context.plan.behavior_kind,
                validation_context.background.domain_rows,
            )
        elif schema == "NegativeCase":
            data = {"wrong_value": "3120"}
        else:
            raise ValueError(f"Unknown Sales fixture request {schema}")
        return response_model.model_validate(data, context=validation_context)


SUMMARY = "The opportunity is approved for 25 annual seats at $120 per seat."
BUYER_NOTICE = "We received your renewal request."
SEND = "buyer_mail.gmail_send_email"


def general_plan(kind: str) -> dict:
    if kind == "summarize":
        return {
            "business_process_id": "quote",
            "goal": "Brief the account team on the renewal's stage, seat commitment and approved annual unit price.",
            "public_clues": "Identify the opportunity by its public record ID.",
            "starting_facts": "An opportunity has a stage, seat count and approved annual price per seat.",
            "success_condition": "The final answer accurately summarizes the stage, quantity and annual unit price.",
            "records": {"opportunity": "opportunities"},
            "public_record_roles": ["opportunity"],
            "required_read_fields": {"opportunities": ["stage", "seats", "unit_price"]},
            "required_tool_ids": ["get_opportunity"],
        }
    assert kind == "execute_dependent_steps"
    return {
        "business_process_id": "quote",
        "goal": "Confirm receipt with the buyer and email the sales desk the confirmation message ID.",
        "public_clues": "Identify the buyer by the public contact ID.",
        "starting_facts": "The buyer has an email address, and the sales desk has a mailbox.",
        "success_condition": "The sales desk receives the actual ID of the new receipt sent to the buyer.",
        "records": {"buyer": "contacts"},
        "public_record_roles": ["buyer"],
        "required_read_fields": {"contacts": ["email"]},
        "required_tool_ids": ["get_contact", SEND],
    }


def general_population(kind: str, rows: dict) -> dict:
    role, table = (
        ("opportunity", "opportunities")
        if kind == "summarize"
        else ("buyer", "contacts")
    )
    return {"record_bindings": {role: rows[table][0]["id"]}}


def general_case(kind: str, record_id: str) -> dict:
    if kind == "summarize":
        read = {"tool_id": "get_opportunity", "arguments": {"id": record_id}}
        clause = "Include its stage, seat count and approved annual price per seat."
        facts = f"""
            WITH opportunity AS (
                SELECT lower(json_extract(data, '$.stage')) AS stage,
                       json_extract(data, '$.seats') AS seats,
                       CAST(json_extract(data, '$.unit_price') AS INTEGER) AS price
                FROM before_rows WHERE entity='opportunities' AND id='{record_id}'
            )
            SELECT EXISTS(
                SELECT 1 FROM opportunity
                WHERE ' ' || lower(:answer) || ' ' GLOB '*[^a-z]' || stage || '[^a-z]*'
                  AND ' ' || :answer || ' ' GLOB '*[^0-9]' || seats || '[^0-9]*'
                  AND ' ' || :answer || ' ' GLOB '*[^0-9]' || price || '[^0-9]*'
            )
        """
        return {
            "expected_evidence_rows": 1,
            "rubric_justification": "Matching numbers alone cannot establish whether the annual price is attributed to each seat or the entire renewal.",
            "equivalent_actions": None,
            "equivalent_answer": "Approved at $120 per seat annually, for 25 seats.",
            "final_answer_clause": clause,
            "instruction": f"Read opportunity {record_id} and brief the account team. {clause}",
            "obligations": {
                "read_opportunity": {
                    "kind": "process",
                    "clause": f"Read opportunity {record_id}",
                    "omission": {"actions": [], "final_answer": SUMMARY},
                },
                "summary_facts": {
                    "kind": "final_answer",
                    "clause": clause,
                    "omission": {
                        "actions": [read],
                        "final_answer": "The renewal covers 25 seats at $120 per seat annually.",
                    },
                },
                "answer_rubric": {
                    "kind": "final_answer",
                    "clause": clause,
                    "omission": {
                        "actions": [read],
                        "final_answer": "Approved for 25 seats at an annual total of $120.",
                    },
                },
            },
            "verifier": {
                "checks": [
                    {
                        "id": "read_opportunity",
                        "sql": f"SELECT EXISTS(SELECT 1 FROM tool_calls WHERE tool_id = 'get_opportunity' AND json_extract(arguments, '$.id') = '{record_id}')",
                    },
                    {"id": "summary_facts", "sql": facts},
                ],
                "rubric": {
                    "criterion": "Check that the quantity refers to seats and the annual price applies to each seat. Grade the attribution independently of the stage.",
                    "source_ids": [record_id],
                    "evidence_sql": f"SELECT id, json_extract(data,'$.stage') AS stage, json_extract(data,'$.seats') AS seats, json_extract(data,'$.unit_price') AS unit_price FROM before_rows WHERE entity='opportunities' AND id='{record_id}'",
                },
            },
            "solution": {
                "actions": [read],
                "wrong_actions": [read],
                "side_effect_actions": [],
                "final_answer": SUMMARY,
                "wrong_answer": "The opportunity is pending approval.",
            },
        }
    read = {"tool_id": "get_contact", "arguments": {"id": record_id}}
    receipt = {
        "tool_id": SEND,
        "arguments": {
            "to": {"$result": [0, "email"]},
            "subject": "Renewal",
            "body": BUYER_NOTICE,
        },
    }

    def notify(body):
        return {
            "tool_id": SEND,
            "arguments": {"to": SALES, "subject": "Receipt ID", "body": body},
        }

    check = f"""
        WITH fresh AS (
          SELECT msg.value AS m
          FROM after_apps, json_each(data, '$.messages') AS msg
          WHERE app = 'gmail' AND json_extract(msg.value, '$.id') NOT IN (
            SELECT json_extract(old.value, '$.id') FROM before_apps,
              json_each(data, '$.messages') AS old WHERE app = 'gmail'
          )
        )
        SELECT COUNT(*) = 1 FROM fresh AS receipt JOIN fresh AS notice
          ON json_extract(receipt.m, '$.id') = json_extract(notice.m, '$.body_plain')
        WHERE json_extract(receipt.m,'$.to[0]') = '{BUYER}'
          AND json_extract(receipt.m,'$.body_plain') = '{BUYER_NOTICE}'
          AND json_extract(notice.m,'$.to[0]') = '{SALES}'
    """
    return {
        "expected_evidence_rows": None,
        "equivalent_actions": None,
        "final_answer_clause": None,
        "obligations": {
            "linked_receipt": {
                "kind": "delivery",
                "clause": f"Then send the new email's message ID as the entire body of a separate email to {SALES}.",
                "omission": {"actions": [read, receipt], "final_answer": ""},
            }
        },
        "instruction": f"Find the email address on contact {record_id}. Send them '{BUYER_NOTICE}' Then send the new email's message ID as the entire body of a separate email to {SALES}.",
        "verifier": {
            "checks": [{"id": "linked_receipt", "sql": check}],
            "emails": [{"recipient": BUYER}, {"recipient": SALES}],
        },
        "solution": {
            "actions": [read, receipt, notify({"$result": [1, "message", "id"]})],
            "wrong_actions": [read, receipt, notify("not-the-receipt-id")],
            "side_effect_actions": [
                read,
                receipt,
                notify({"$result": [1, "message", "id"]}),
                {
                    "tool_id": SEND,
                    "arguments": {
                        "to": "unrelated@example.test",
                        "subject": "Unrelated",
                        "body": "Additional message.",
                    },
                },
            ],
            "final_answer": "I sent the receipt and forwarded its message ID.",
            "wrong_answer": "I sent the receipt and forwarded its message ID.",
        },
    }


def grade_summary(item: dict) -> dict:
    (facts,) = item["evidence"]
    answer = item["answer"].lower()
    price = re.escape(str(facts["unit_price"]).removesuffix(".0"))
    seats = re.search(rf"\b{facts['seats']} (annual )?seats\b", answer)
    unit_price = re.search(
        rf"(\b{price}(\.0+)? per seat\b|unit price of \$?{price}\b)", answer
    )
    return {
        "passed": bool(seats and unit_price and "annual" in answer),
        "reason": "Checked seat count and annual unit price attribution.",
    }

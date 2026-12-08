"""Stable company people and historical events shared by a world's scenarios."""

from datetime import UTC, datetime, timedelta

from ...models import CompanySpec, DomainModel, JsonObject, ServicesSpec
from ...runtime.domain_store import DomainRows
from ...runtime.seeds import earliest_scenario_time, stable_id
from ...scenarios import BackgroundPerson, HistoricalEvent, WorldBackground


_FIRST = (
    "Ada",
    "Amara",
    "Arun",
    "Celia",
    "Dev",
    "Elena",
    "Evan",
    "Idris",
    "Inez",
    "Jin",
    "Kai",
    "Lena",
    "Maya",
    "Noah",
    "Nora",
    "Omar",
    "Ravi",
    "Sofia",
    "Tara",
    "Zoe",
)
_LAST = (
    "Ali",
    "Baker",
    "Campos",
    "Chen",
    "Costa",
    "Davis",
    "Diaz",
    "Ellis",
    "Foster",
    "Garcia",
    "Ito",
    "Kim",
    "Kumar",
    "Lee",
    "Martin",
    "Mensah",
    "Ortiz",
    "Patel",
    "Rivera",
    "Wilson",
)

_HISTORY = (
    (
        "Review complete",
        "The {process} review for case {case} is complete. The confirmation is on file.",
    ),
    (
        "Records received",
        "We received the documents for {process} case {case} and filed them with the original request.",
    ),
    (
        "Status confirmed",
        "The team confirmed the status of {process} case {case} during the morning check.",
    ),
)


def _people(revision: str, role: str, count: int) -> list[BackgroundPerson]:
    people = []
    for index in range(count):
        key = stable_id(revision, f"population/{role}/{index}")
        first = _FIRST[int(key[:8], 16) % len(_FIRST)]
        last = _LAST[int(key[8:], 16) % len(_LAST)]
        people.append(
            BackgroundPerson(
                id=("U" if role == "employees" else "C") + key,
                first_name=first,
                last_name=last,
                email=f"{first.lower()}.{last.lower()}.{key}@{role}.example.test",
            )
        )
    return people


def _background_rows(
    domain: DomainModel, people: dict[str, list[BackgroundPerson]], revision: str
) -> DomainRows:
    rosters = {
        name: people[role]
        for name, entity in domain.entities.items()
        if (role := entity.population_role or name) in people
    }
    ids = {name: [p.id for p in roster] for name, roster in rosters.items() if roster}
    # Reserve dependency IDs before creating rows, including cyclic foreign keys.
    pending = list(ids)
    while pending:
        entity = domain.entities[pending.pop()]
        for spec in entity.fields.values():
            if spec.type == "reference" and spec.required and spec.target not in ids:
                ids[spec.target] = [
                    stable_id(revision, f"population/reference/{spec.target}")
                ]
                pending.append(spec.target)
    rows: DomainRows = {}
    for name, keys in ids.items():
        entity = domain.entities[name]
        rows[name] = []
        for index, key in enumerate(keys):
            row: JsonObject = {"id": key}
            identity: dict[str, str] = {}
            if roster := rosters.get(name):
                person = roster[index]
                address = f"{100 + index} Market Street"
                identity = {
                    "name": person.name,
                    "first_name": person.first_name,
                    "last_name": person.last_name,
                    "email": person.email,
                    "address": address,
                    "billing_address": address,
                }
            for field, spec in entity.fields.items():
                if spec.type == "string" and field in identity:
                    row[field] = identity[field]
                elif field in entity.population_defaults:
                    row[field] = entity.population_defaults[field]
                elif spec.required:
                    number = int(stable_id(key, field), 16)
                    if spec.type == "reference":
                        targets = ids[spec.target]
                        row[field] = targets[number % len(targets)]
                    elif spec.type == "enum":
                        row[field] = spec.values[number % len(spec.values)]
                    elif spec.type == "boolean":
                        row[field] = bool(number % 2)
                    elif spec.type in {"integer", "number"}:
                        row[field] = 1 + number % 100
                    else:
                        row[field] = (
                            f"{field.replace('_', ' ').capitalize()} {index + 1}"
                        )
            rows[name].append(row)
    return rows


def build_background(
    revision: str, company: CompanySpec, domain: DomainModel, services: ServicesSpec
) -> WorldBackground | None:
    scale = company.scale
    if not scale or not any((scale.customers, scale.employees, scale.events)):
        return None
    customers = _people(revision, "customers", scale.customers or 0)
    employees = _people(revision, "employees", scale.employees or 0)
    days = scale.historical_days or 1
    end = earliest_scenario_time(days) - timedelta(days=1)
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    span = timedelta(days=min(days, (end - epoch).days))
    apps = sorted({s.app for s in services.services if s.app in {"gmail", "slack"}})
    processes = [p.id.replace("_", " ") for p in company.business_processes]
    events = []
    count = scale.events or 0
    for index in range(count):
        key = stable_id(revision, f"population/event/{index}")
        process = processes[index % len(processes)] if processes else "operations"
        subject, message = _HISTORY[int(key[:8], 16) % len(_HISTORY)]
        case = key[:6].upper()
        events.append(
            HistoricalEvent(
                id=key,
                at=end - span + span * ((index + 1) / (count + 1)),
                app=apps[index % len(apps)] if apps else None,
                customer_id=customers[index % len(customers)].id if customers else None,
                employee_id=employees[index % len(employees)].id if employees else None,
                subject=f"{subject}: {process} {case}",
                text=message.format(process=process, case=case),
            )
        )
    return WorldBackground(
        world_revision=revision,
        as_of=end,
        employees=employees,
        customers=customers,
        events=events,
        domain_rows=_background_rows(
            domain, {"customers": customers, "employees": employees}, revision
        ),
    )

"""Track public clues available before each reference lookup."""

import re
from datetime import datetime

from pydantic import JsonValue

from ..models import DomainToolSpec, JsonObject, ToolSpec
from ..scenarios import InfeasibleScenario

_ADDRESS = re.compile(r"(?<![\w.+%-])[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")
_SEARCH_ARGUMENT = {
    "gmail_find_email": "query",
    "gmail_list_emails": "query",
    "slack_find_message": "query",
    "slack_find_message_in_channel": "query",
    "slack_find_user_by_email": "email",
    "slack_find_user_by_name": "query",
}


def _strings(value: JsonValue) -> set[str]:
    if isinstance(value, str):
        return {value.casefold()}
    if isinstance(value, dict):
        return {s for v in value.values() for s in _strings(v)}
    if isinstance(value, list):
        return {s for v in value for s in _strings(v)}
    return set()


def _addresses(texts: set[str]) -> set[str]:
    return {address for text in texts for address in _ADDRESS.findall(text)}


def _is_timestamp(value: str) -> bool:
    # An agent can compute a date or convert a public time into another zone.
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


class LookupEvidence:
    def __init__(self, instruction: str, tools: list[ToolSpec]) -> None:
        self._texts = _strings(instruction)
        self._arguments: dict[str, str] = {}
        for tool in tools:
            self._texts.update(_strings(tool.description))
            self._texts.update(_strings(tool.parameters))
            if isinstance(tool, DomainToolSpec):
                self._arguments[tool.id] = "filters"
            elif field := _SEARCH_ARGUMENT.get(tool.native_name):
                self._arguments[tool.id] = field
        self._known = _addresses(self._texts)

    def check(self, step: int, tool: str, arguments: JsonObject) -> None:
        field = self._arguments.get(tool)
        if field is None:
            return
        value = arguments.get(field)
        missing = _addresses(_strings(value)) - self._known
        if missing:
            raise InfeasibleScenario(
                f"Reference used an undiscovered lookup address {min(missing)!r} "
                f"at call {step} ({tool}.{field}). Start with public clues and "
                "retrieve the address from an earlier tool result."
            )
        # Domain filters require exact equality. Mail and chat queries can
        # legitimately use synonyms or partial terms to explore the inbox.
        if field == "filters" and isinstance(value, dict):
            for name, term in value.items():
                if not isinstance(term, str) or not term or _is_timestamp(term):
                    continue
                clue = re.compile(rf"(?<![\w-]){re.escape(term.casefold())}(?![\w-])")
                if not any(clue.search(text) for text in self._texts):
                    raise InfeasibleScenario(
                        f"Reference used an undiscovered equality filter {term!r} "
                        f"at call {step} ({tool}.filters.{name}). Start with public "
                        "filters or list records before narrowing the search."
                    )

    def observe(self, arguments: JsonObject, result: JsonValue) -> None:
        # A write receipt can simply echo a solver-supplied value.
        supplied = _strings(arguments)
        observed = _strings(result) - supplied
        self._texts.update(observed)
        self._known.update(_addresses(observed) - _addresses(supplied))

"""Resolve explicit record references before correspondence reaches a mailbox."""

import re
from collections.abc import Mapping


class MessageRecords:
    def __init__(self, groups: Mapping[str, Mapping[str, str]]) -> None:
        self.groups = groups
        # Only opaque, declared keys are reserved in prose. Ordinary names such
        # as Berlin can also be keys, so never substitute a bare word.
        self.reserved = {
            key.casefold()
            for records in groups.values()
            for key in records
            if any(c.isalpha() for c in key) and any(c.isdigit() for c in key)
        }

    def _substitute(self, match: re.Match[str]) -> str:
        name = match[1]
        group, separator, key = name.partition(":")
        if separator:
            records = self.groups.get(group, {})
            if key in records:
                return records[key]
        else:
            matches = {rows[name] for rows in self.groups.values() if name in rows}
            if len(matches) > 1:
                raise ValueError(f"Ambiguous record placeholder {name!r}")
            if matches:
                return matches.pop()
        raise ValueError(f"Unknown record placeholder {name!r}")

    def render(self, text: str) -> str:
        rendered = re.sub(r"\[\[record:([^\[\]\n]+)\]\]", self._substitute, text)
        if "[[record:" in rendered:
            raise ValueError("Use a complete [[record:name]] placeholder")
        for token in re.findall(r"[\w-]+", rendered):
            if token.casefold() in self.reserved:
                raise ValueError(
                    f"Unresolved local record key {token!r} in correspondence. "
                    "Use an explicit [[record:name]] placeholder."
                )
        return rendered

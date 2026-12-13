"""Read email text for semantic checks and compare prescribed email answers."""

import re
from html.parser import HTMLParser

from ..task_plans import EmailBodyMatch


_NON_TEXT = {"head", "script", "style", "template", "title"}
_VOID = set(
    "area base br col embed hr img input link meta param source track wbr".split()
)
_BREAKS = set(
    "address article aside blockquote br div footer h1 h2 h3 h4 h5 h6 header hr "
    "li main ol p pre section table td th tr ul".split()
)


def _hidden(tag: str, attrs: list[tuple[str, str | None]]) -> bool:
    if tag in _NON_TEXT:
        return True
    for name, value in attrs:
        if name == "hidden":
            return True
        if name == "style" and value:
            for declaration in value.casefold().split(";"):
                prop, _, setting = declaration.partition(":")
                if (prop.strip(), setting.replace("!important", "").strip()) in {
                    ("display", "none"),
                    ("visibility", "hidden"),
                    ("visibility", "collapse"),
                }:
                    return True
    return False


class _EmailText(HTMLParser):
    """Read body text without executing markup or resolving external styles."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hidden: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.hidden or _hidden(tag, attrs):
            if tag not in _VOID:
                self.hidden.append(tag)
        elif tag in _BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
        elif tag in _BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(re.sub(r"\s+", " ", data))


def email_text(plain: str | None, html: str | None) -> str:
    """AutomationBench populates both parts for plain mail and only HTML for rich mail."""
    if plain is not None:
        return plain
    if not html:
        return ""
    parser = _EmailText()
    parser.feed(html)
    parser.close()
    lines = "".join(parser.parts).splitlines()
    return "\n".join(line.strip() for line in lines if line.strip())


_GREETING = re.compile(
    r"(?:hi|hello|hey|dear|greetings|good morning|good afternoon|good evening)"
    r"(?:,?\s+(.+?))?[,!.]?",
    re.IGNORECASE,
)
_CLOSINGS = {
    "thanks",
    "thank you",
    "many thanks",
    "best",
    "regards",
    "best regards",
    "kind regards",
    "warm regards",
    "best wishes",
    "sincerely",
    "cheers",
}
_NAME = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*\.?")


def _name(value: str) -> bool:
    words = value.split()
    return 1 <= len(words) <= 5 and all(
        _NAME.fullmatch(word) and not word[0].islower() for word in words
    )


def _greeting(line: str) -> bool:
    match = _GREETING.fullmatch(line.strip())
    if match is None:
        return False
    addressee = match[1]
    return (
        not addressee
        or addressee.casefold() in {"all", "everyone", "team", "there"}
        or _name(addressee)
    )


def _signoff(text: str) -> bool:
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if len(lines) == 1 and lines[0].startswith(("-", "—")):
        return _name(lines[0][1:].strip())
    return (
        len(lines) in (1, 2)
        and lines[0].rstrip(",.!").casefold() in _CLOSINGS
        and (len(lines) == 1 or _name(lines[1]))
    )


def email_body_matches(observed: object, expected: str, mode: EmailBodyMatch) -> bool:
    if not isinstance(observed, str):
        return False
    if mode == "exact":
        return observed == expected

    answer = expected.replace("\r\n", "\n").strip()
    body = observed.replace("\r\n", "\n").strip()
    first, newline, rest = body.partition("\n")
    candidates = [body]
    if newline and _greeting(first):
        candidates.append(rest.strip())
    for candidate in candidates:
        if candidate == answer:
            return True
        if candidate.startswith(answer):
            footer = candidate[len(answer) :].lstrip(" \t")
            if footer.startswith("\n") and _signoff(footer):
                return True
    return False

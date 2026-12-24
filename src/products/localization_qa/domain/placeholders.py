"""Placeholders, tags and ICU MessageFormat in a translated string."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

FORMAT = r"[#0\-+]*+\d*+(?:\.\d+)?"
TOKEN = re.compile(
    r"(?P<escaped>%%)"
    r"|(?P<double>\{\{[^{}]+\}\})"
    r"|(?P<dollar>\$\{[^{}]+\})"
    r"|(?P<nest>\$t\([^)]{0,500}\))"
    rf"|(?P<named>%\(\w+\){FORMAT}[a-zA-Z])"
    rf"|(?P<indexed>%\d+\${FORMAT}(?:l{{0,2}}[diufsxXeEgGcp]|@))"
    rf"|(?P<printf>(?<!\d)%{FORMAT}(?:l{{0,2}}[diufsxXeEgGcp]|@)(?![a-z]))"
    r"|(?P<brace>\{[A-Za-z_][\w.]*\}|\{\d*\})"
    r"|(?P<formatted>\{\s*\w+\s*,\s*(?:number|date|time|spellout|ordinal|duration)\b[^{}]{0,200}\})"
)
TAG = re.compile(r"</?[A-Za-z0-9][\w-]*(?:\s[^<>]*)?/?>")
TAG_NAME = re.compile(r"^<(/?)([\w-]+).*?(/?)>$", re.S)
ICU_START = re.compile(r"\{\s*\w+\s*,\s*(?:plural|select|selectordinal)\s*,")
ICU_KINDS = ("plural", "select", "selectordinal")
BRANCH = re.compile(r"\s*(=\d+|[\w-]+)\s*(?=\{)")
MAX_DEPTH = 10


class IcuError(ValueError):
    pass


@dataclass
class Icu:
    args: set[str] = field(default_factory=set)
    branches: dict[tuple[str, str], set[str]] = field(default_factory=dict)  # by argument and kind


def is_icu(text: str) -> bool:
    return ICU_START.search(text) is not None


def parse_icu(text: str) -> Icu:
    found = Icu()
    _message(text, 0, found)
    return found


def _opens_quote(text: str, i: int, quoted: bool) -> bool:
    return text[i] == "'" and (quoted or text[i + 1 : i + 2] in ("{", "}"))


def _block(text: str, start: int) -> tuple[str, int]:
    """What is inside the {...} that begins at `start`, and the place after it."""
    depth, quoted, i = 0, False, start
    while i < len(text):
        char = text[i]
        if char == "'" and text[i + 1 : i + 2] == "'":
            i += 1
        elif _opens_quote(text, i, quoted):
            quoted = not quoted
        elif not quoted and char == "{":
            depth += 1
        elif not quoted and char == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : i], i + 1
        i += 1
    raise IcuError("a { is never closed")


def _message(text: str, depth: int, found: Icu) -> None:
    if depth > MAX_DEPTH:
        raise IcuError("nested too deeply")
    i, quoted = 0, False
    while i < len(text):
        char = text[i]
        if _opens_quote(text, i, quoted):
            quoted = not quoted
        elif not quoted and char == "}":
            raise IcuError("a } has no matching {")
        elif not quoted and char == "{":
            body, i = _block(text, i)
            _argument(body, depth, found)
            continue
        i += 1


def _argument(body: str, depth: int, found: Icu) -> None:
    name, *rest = (piece.strip() for piece in body.split(",", 2))
    if not re.fullmatch(r"\w+", name):
        raise IcuError(f"'{name[:30]}' is not a valid argument name")
    found.args.add(name)
    if len(rest) < 2 or rest[0] not in ICU_KINDS:
        return
    text, i, here = re.sub(r"^offset:\d+\s*", "", rest[1]), 0, set()
    while i < len(text):
        match = BRANCH.match(text, i)
        if not match:
            if near := text[i:].strip():
                raise IcuError(f"branch expected near '{near[:20]}'")
            break
        here.add(match[1])
        inner, i = _block(text, match.end())
        _message(inner, depth + 1, found)
    if "other" not in here:
        raise IcuError(f"'{name}' has no 'other' branch")
    found.branches.setdefault((name, rest[0]), set()).update(here)


def tokens(text: str) -> Counter[str]:
    """The style of "{price, number, integer}" may differ between languages. Its name and kind may not."""
    return Counter(
        re.sub(r"\s", "", m[0] if m.lastgroup != "formatted" else ",".join(m[0].strip("{}").split(",")[:2]).join("{}"))
        for m in TOKEN.finditer(text) if m.lastgroup != "escaped"
    )


def printf_order(text: str) -> list[str]:
    """The kinds of unnumbered printf placeholders. Their order decides which value goes where."""
    return [m[0][-1] for m in TOKEN.finditer(text) if m.lastgroup == "printf"]


def tags(text: str) -> Counter[str]:
    return Counter(TAG_NAME.sub(r"<\1\2>", tag).lower() for tag in TAG.findall(text))


def strip_tokens(text: str) -> str:
    return TAG.sub(" ", TOKEN.sub(" ", text))

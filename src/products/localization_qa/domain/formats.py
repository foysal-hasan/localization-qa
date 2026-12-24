"""Reads JSON resource files and gettext PO files into one list of entries."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from foundation.domain.errors import InvalidInput

MAX_STRINGS, MAX_KEY, MAX_STRING, MAX_DEPTH = 20_000, 1000, 20_000, 50
CATEGORIES = ("zero", "one", "two", "few", "many", "other")


@dataclass
class Entry:
    key: str
    source: str
    target: str | None  # None: the key is not in the translated file
    line: int | None = None
    category: str | None = None  # plural category, or "index 0" for PO
    fuzzy: bool = False


@dataclass
class Catalog:
    entries: list[Entry] = field(default_factory=list)
    extra_keys: list[str] = field(default_factory=list)
    duplicate_keys: list[str] = field(default_factory=list)
    plural_groups: list[tuple[str, set[str]]] = field(default_factory=list)  # JSON: key and categories present
    po_plurals: list[tuple[str, int, int]] = field(default_factory=list)  # key, line and number of forms
    nplurals: int | None = None


def read_catalog(name: str, target: str, source: str) -> Catalog:
    if name.lower().endswith((".po", ".pot")):
        catalog = read_po(target)
    elif not source.strip():
        raise InvalidInput("JSON files need a source file to compare with.")
    else:
        catalog = read_json_pair(source, target)
    if len(catalog.entries) > MAX_STRINGS:
        raise InvalidInput(f"This file has {len(catalog.entries):,} strings. Check at most {MAX_STRINGS:,} at a time.")
    return catalog


def _check_text(key: str, text: str) -> None:
    if len(text) > MAX_STRING:
        raise InvalidInput(f"The text of “{key[:60]}” is longer than {MAX_STRING:,} characters.")


def load_json(text: str, label: str) -> tuple[dict[str, str], list[str]]:
    """Every string by its path, and the keys that appear twice."""
    duplicates: list[str] = []

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        seen: dict[str, Any] = {}
        for key, value in items:
            if key in seen:
                duplicates.append(key)
            seen[key] = value
        return seen

    try:
        data = json.loads(text.lstrip("\ufeff"), object_pairs_hook=pairs)
    except json.JSONDecodeError as e:
        raise InvalidInput(f"{label} is not valid JSON: {e.msg} at line {e.lineno}, column {e.colno}.") from e
    except RecursionError as e:
        raise InvalidInput(f"{label} is nested too deeply.") from e
    if not isinstance(data, dict):
        raise InvalidInput(f"{label} must contain a JSON object.")
    flat: dict[str, str] = {}
    for path, value in _strings(data, "", label, 0):
        if path in flat:
            duplicates.append(path)
        flat[path] = value
        if len(flat) > MAX_STRINGS:
            raise InvalidInput(f"{label} has more than {MAX_STRINGS:,} strings. Check a part of it at a time.")
    return flat, duplicates


def _strings(node: Any, path: str, label: str, depth: int) -> Iterator[tuple[str, str]]:
    if depth > MAX_DEPTH:
        raise InvalidInput(f"{label} is nested too deeply.")
    if isinstance(node, dict | list):
        children = node.items() if isinstance(node, dict) else enumerate(node)
        for name, child in children:
            inner = f"{path}[{name}]" if isinstance(node, list) else f"{path}.{name}" if path else str(name)
            if len(inner) > MAX_KEY:
                raise InvalidInput(f"The key “{inner[:60]}…” is longer than {MAX_KEY:,} characters.")
            yield from _strings(child, inner, label, depth + 1)
    elif isinstance(node, str):
        _check_text(path, node)
        if "\x00" in node + path or any("\ud800" <= c <= "\udfff" for c in node + path):
            raise InvalidInput(f"{label} has a character that cannot be saved in “{path[:60]!a}”.")
        yield path, node


def _plural_bases(flat: dict[str, str]) -> dict[str, set[str]]:
    groups: dict[str, set[str]] = {}
    for key in flat:
        base, _, suffix = key.rpartition("_")
        if base and suffix in CATEGORIES:
            groups.setdefault(base, set()).add(suffix)
    return {
        base: found for base, found in groups.items()
        if "other" in found and (len(found) > 1 or "count" in flat[f"{base}_other"])
    }


def read_json_pair(source_text: str, target_text: str) -> Catalog:
    source, twice_in_source = load_json(source_text, "The source file")
    target, twice_in_target = load_json(target_text, "The translated file")
    catalog = Catalog(
        duplicate_keys=[f"{k} (source)" for k in twice_in_source] + [f"{k} (target)" for k in twice_in_target]
    )
    groups = _plural_bases(source)
    grouped = {f"{base}_{c}" for base in groups for c in CATEGORIES}
    catalog.entries = [Entry(key, text, target.get(key)) for key, text in source.items() if key not in grouped]
    for base, source_forms in groups.items():
        present = [c for c in CATEGORIES if f"{base}_{c}" in target]
        catalog.plural_groups.append((base, set(present)))
        for c in present:
            origin = c if c in source_forms else "other"
            catalog.entries.append(
                Entry(f"{base}_{c}", source[f"{base}_{origin}"], target[f"{base}_{c}"], category=c)
            )
    catalog.extra_keys = [k for k in target if k not in source and k not in grouped]
    return catalog


ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
INNER_QUOTE = re.compile(r'(?<!\\)(?:\\\\)*"')
STATEMENT = re.compile(r"(msgctxt|msgid_plural|msgid|msgstr(?:\[\d{1,3}\])?)\s+(.*)$", re.S)


def _unquote(raw: str, line: int) -> str:
    raw = raw.strip()
    if len(raw) < 2 or raw[0] != '"' or raw[-1] != '"' or INNER_QUOTE.search(raw[1:-1]):
        raise InvalidInput(f"PO file line {line}: expected a quoted string.")
    return re.sub(r"\\(.)", lambda m: ESCAPES.get(m[1], m[0]), raw[1:-1])


@dataclass
class _Block:
    """The lines of one PO entry."""

    line: int = 0
    words: dict[str, list[str]] = field(default_factory=dict)
    flags: set[str] = field(default_factory=set)
    last: str = ""

    def text(self, word: str) -> str | None:
        return "".join(self.words[word]) if word in self.words else None

    @property
    def translated(self) -> bool:
        return self.last.startswith("msgstr")


def read_po(text: str) -> Catalog:
    catalog = Catalog()
    seen: set[str] = set()
    for block in _po_blocks(text):
        _add_block(catalog, block, seen)
    if not catalog.entries:
        raise InvalidInput("No translatable entries found in the PO file.")
    return catalog


def _po_blocks(text: str) -> Iterator[_Block]:
    block = _Block()
    for number, raw in enumerate(text.lstrip("\ufeff").split("\n"), 1):
        line = raw.strip()
        if not line:
            yield block
            block = _Block()
        elif line.startswith("#"):
            if block.translated:
                yield block
                block = _Block()
            if line.startswith("#,"):
                block.flags |= {f.strip() for f in line[2:].split(",")}
        elif line.startswith('"'):
            if not block.last:
                raise InvalidInput(f"PO file line {number}: text without a keyword.")
            block.words[block.last].append(_unquote(line, number))
        else:
            match = STATEMENT.match(line)
            if not match:
                raise InvalidInput(f"PO file line {number}: not understood: {line[:40]}")
            word = match[1]
            if word in ("msgctxt", "msgid") and block.translated:
                yield block
                block = _Block()
            if word in block.words:
                raise InvalidInput(f"PO file line {number}: repeated {word}.")
            block.line, block.last = block.line or number, word
            block.words[word] = [_unquote(match[2], number)]
    yield block


def _add_block(catalog: Catalog, block: _Block, seen: set[str]) -> None:
    msgid, context, plural = block.text("msgid"), block.text("msgctxt"), block.text("msgid_plural")
    if msgid is None:
        return
    if not msgid and context is None:
        found = re.search(r"nplurals\s*=\s*(\d{1,3})", block.text("msgstr") or "")
        catalog.nplurals = int(found[1]) if found else None
        return
    key = f"{context} | {msgid}" if context is not None else msgid
    if key in seen:
        catalog.duplicate_keys.append(key)
    seen.add(key)
    forms = {int(word[7:-1]): block.text(word) or "" for word in block.words if word.startswith("msgstr[")}
    for text in (msgid, plural or "", block.text("msgstr") or "", *forms.values()):
        _check_text(key, text)
    fuzzy = "fuzzy" in block.flags
    if plural is None:
        catalog.entries.append(Entry(key, msgid, block.text("msgstr"), block.line, fuzzy=fuzzy))
        return
    catalog.po_plurals.append((key, block.line, len(forms)))
    for index, text in sorted(forms.items()):
        origin = msgid if index == 0 and len(forms) > 1 else plural
        catalog.entries.append(Entry(key, origin, text, block.line, f"index {index}", fuzzy))

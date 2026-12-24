"""The glossary: which translation a term needs, and which ones are forbidden."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from foundation.domain.errors import InvalidInput
from foundation.domain.files import read_table

MAX_TERMS, MAX_TERM, MAX_FORBIDDEN = 1000, 200, 20
SPACED_SCRIPTS = re.compile(r"[A-Za-zÀ-ɏͰ-ӿ]")


@dataclass(frozen=True)
class Term:
    source: str
    target: str
    forbidden: tuple[str, ...] = ()

    @property
    def translated(self) -> bool:
        return self.source != self.target


def load_glossary(text: str) -> list[Term]:
    columns, rows = read_table(text.encode(), "The glossary")
    if not {"source", "target"} <= columns:
        raise InvalidInput("The glossary needs a header row with 'source' and 'target' (and optionally 'forbidden').")
    terms = []
    for row in rows:
        if not row["source"] or not row["target"]:
            continue
        forbidden = tuple(f.strip() for f in row.get("forbidden", "").split(";") if f.strip())
        if max(map(len, (row["source"], row["target"], *forbidden))) > MAX_TERM or len(forbidden) > MAX_FORBIDDEN:
            raise InvalidInput(f"The glossary entry “{row['source'][:60]}” is too long.")
        terms.append(Term(row["source"], row["target"], forbidden))
        if len(terms) > MAX_TERMS:
            raise InvalidInput(f"A glossary can have up to {MAX_TERMS:,} terms.")
    return terms


class TermText:
    """A text in which many terms are looked up. Most are ruled out without a regular expression."""

    def __init__(self, text: str):
        self._text, self._folded = text, _fold(text)

    def has(self, term: str, inflected: bool) -> bool:
        """Whole words. If inflected, a longer word may change its last two letters and add an ending."""
        if not SPACED_SCRIPTS.search(term):
            return term in self._text
        start, pattern = _pattern(term, inflected)
        return start in self._folded and pattern.search(self._text) is not None


@lru_cache(maxsize=50_000)
def _pattern(term: str, inflected: bool) -> tuple[str, re.Pattern[str]]:
    """The letters that any match begins with, and the pattern itself."""
    words, parts = term.split(), []
    for word in words:
        if inflected and len(word) >= 5:
            parts.append(re.escape(word[: max(4, len(word) - 2)]) + r"\w*")
        else:
            parts.append(re.escape(word) + (r"\w{0,2}" if inflected else r"(?:s|es)?"))
    first = words[0][: max(4, len(words[0]) - 2)] if inflected and len(words[0]) >= 5 else words[0]
    return _fold(first), re.compile(r"(?<!\w)" + r"\s+".join(parts) + r"(?!\w)", re.I)


def _fold(text: str) -> str:
    """Lower case in which everything that a pattern without case treats as equal is equal."""
    return text.casefold().replace("ı", "i").replace("\u0307", "")

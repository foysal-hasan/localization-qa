"""Checks without AI. Each finding names a rule, a severity and the string it belongs to."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from foundation.domain.errors import InvalidInput

from .formats import Catalog, Entry, read_catalog
from .placeholders import IcuError, is_icu, parse_icu, printf_order, strip_tokens, tags, tokens
from .terms import Term, TermText, load_glossary

SEVERITIES = ("error", "warning", "info")
LANGUAGES = json.loads((Path(__file__).parents[1] / "data" / "languages.json").read_text(encoding="utf-8"))
SAME_LANGUAGE = {"no": "nb", "nn": "nb", "iw": "he"}
# In these languages the form for "one" is also used for 21, 31 and so on, so it needs the number.
ONE_IS_NOT_ONLY_ONE = {"ru", "uk", "be", "hr", "sr", "bs", "sl", "mk", "lt", "lv", "is"}
MAX_FINDINGS, SHOWN = 2000, 1000

type Problem = tuple[str, str, str]  # severity, rule and message


@dataclass
class Options:
    lang: str
    glossary: list[Term] = field(default_factory=list)
    limits: dict[str, int] = field(default_factory=dict)

    @property
    def base(self) -> str:
        code = re.split(r"[-_]", self.lang.strip().lower())[0]
        return SAME_LANGUAGE.get(code, code)


@dataclass(frozen=True)
class Finding:
    severity: str
    rule: str
    key: str
    message: str
    source: str = ""
    target: str = ""
    line: int | None = None
    origin: str = "check"  # or "ai"
    suggestion: str = ""

    def fingerprint(self, lang: str) -> str:
        """The same for the same problem in a later check of this language. It changes when the text changes."""
        raw = "\x1f".join((lang.lower().replace("_", "-"), self.rule, self.key, self.source, self.target, self.message))
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def stored(self, lang: str) -> dict[str, Any]:
        short = {name: getattr(self, name)[:SHOWN] for name in ("key", "message", "source", "target")}
        return asdict(self) | short | {"fingerprint": self.fingerprint(lang)}


def check(request: Mapping[str, Any]) -> dict[str, Any]:
    """Runs in a child process. Returns the number of strings, the findings and how many more there were."""
    catalog = read_catalog(request["name"], request["target"], request["source"])
    options = Options(request["lang"])
    if request["glossary"].strip():
        options.glossary = load_glossary(request["glossary"])
    if request["limits"].strip():
        options.limits = load_limits(request["limits"])
    found = run_checks(catalog, options)
    kept = [f.stored(options.lang) for f in found[:MAX_FINDINGS]]
    return {"strings": len(catalog.entries), "findings": kept, "left_out": len(found) - len(kept)}


def load_limits(text: str) -> dict[str, int]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise InvalidInput(f"The limits file is not valid JSON: {e.msg} at line {e.lineno}.") from e
    except RecursionError as e:
        raise InvalidInput("The limits file is nested too deeply.") from e
    if not isinstance(data, dict) or not all(type(v) is int and v > 0 for v in data.values()):
        raise InvalidInput("The limits file must map keys to positive whole numbers.")
    return data


END_MARKS = {
    "。": ".", "．": ".", "।": ".", "۔": ".", "።": ".", "။": ".", "។": ".", "։": ".",
    "！": "!", "？": "?", "؟": "?", "：": ":", "…": "...", "\u037e": "?",
}


def _ending(text: str, lang: str = "") -> str:
    text = text.rstrip().rstrip("\"'»”’)")
    if text.endswith("..."):
        return "..."
    if lang == "el" and text.endswith(";"):
        return "?"
    last = END_MARKS.get(text[-1:], text[-1:])
    return last if last in (".", "!", "?", ":", "...") else ""


def _edges(text: str) -> tuple[str, str]:
    return text[: len(text) - len(text.lstrip())], text[len(text.rstrip()) :]


def _numbers(plain: str) -> Counter[str]:
    """Digits of any script, without separators, because those differ between languages."""
    found = re.findall(r"\d+(?:[.,\u00a0\u202f\u066b\u066c']\d+)*", plain)
    return Counter("".join(str(int(c)) for c in number if c.isdecimal()) for number in found)


def _names(counter: Counter[str]) -> str:
    return ", ".join(f"{t} x{n}" if n > 1 else t for t, n in counter.items())


def _difference(lost: str, new: str, word: str) -> str:
    return (f" Missing: {lost}." if lost else "") + (f" {word}: {new}." if new else "")


def _icu_problems(source: str, target: str) -> list[Problem]:
    try:
        original = parse_icu(source)
    except IcuError as e:
        return [("warning", "source-icu", f"Source message format is broken: {e}.")]
    try:
        translated = parse_icu(target)
    except IcuError as e:
        return [("error", "icu-syntax", f"Message format is broken: {e}.")]
    problems = []
    if original.args != translated.args:
        lost, new = (", ".join(sorted(a - b)) for a, b in (
            (original.args, translated.args), (translated.args, original.args)))
        problems.append(("error", "placeholder", "Arguments differ." + _difference(lost, new, "Unknown")))
    for (name, kind), branches in original.branches.items():
        got = translated.branches.get((name, kind))
        if got is None:
            problems.append(("error", "icu-structure", f"'{name}' is no longer a {kind}."))
        elif kind == "select" and got != branches:
            wanted = ", ".join(sorted(branches))
            problems.append(("error", "icu-structure", f"Select branches for '{name}' must be {wanted}."))
    return problems


def _is_count(token: str) -> bool:
    return "count" in token or re.fullmatch(r"%(?:\(n\w*\))?l*d", token) is not None


def placeholder_problems(source: str, target: str, category: str | None, lang: str) -> list[Problem]:
    """Placeholders, ICU message format and tags."""
    if is_icu(source):
        return _icu_problems(source, target)
    problems = []
    before, after = tokens(source), tokens(target)
    lost, new = before - after, after - before
    exact = {"zero", "two"} if lang in ONE_IS_NOT_ONLY_ONE else {"zero", "one", "two", "index 0"}
    if lost and category in exact and all(map(_is_count, lost)):
        lost = Counter()  # "One file" is a correct singular without the number.
    if lost:
        problems.append(("error", "placeholder", f"Missing placeholder: {_names(lost)}."))
    if new:
        problems.append(("error", "placeholder", f"Unknown placeholder: {_names(new)}."))
    order, translated = printf_order(source), printf_order(target)
    if not lost and not new and order != translated and len(order) == len(translated):
        problems.append((
            "error", "placeholder-order",
            "Unnumbered placeholders changed order, so values will be swapped. Use numbered ones such as %1$s.",
        ))
    if (before := tags(source)) != (after := tags(target)):
        difference = _difference(_names(before - after), _names(after - before), "Extra")
        problems.append(("error", "markup", "Tags differ." + difference))
    return problems


def check_entry(entry: Entry, options: Options) -> list[Finding]:
    label = f" [{entry.category}]" if entry.category and entry.category.startswith("index") else ""
    return [
        Finding(severity, rule, entry.key + label, message, entry.source, entry.target or "", entry.line)
        for severity, rule, message in _entry_problems(entry, options)
    ]


def _entry_problems(entry: Entry, options: Options) -> Iterator[Problem]:
    source, target, lang = entry.source, entry.target, options.base
    if target is None:
        yield "error", "missing", "This key is missing from the target file."
        return
    if not target.strip():
        if source.strip():
            yield "error", "empty", "The translation is empty."
        return
    if entry.fuzzy:
        yield "warning", "fuzzy", "Marked fuzzy: gettext will show the source text instead."
    yield from placeholder_problems(source, target, entry.category, lang)
    plain_source, plain_target = strip_tokens(source), strip_tokens(target)
    if source == target and lang != "en" and not is_icu(source) and _is_language(plain_source, options.glossary):
        yield "warning", "untranslated", "The translation is identical to the source."
    if re.search(r"\ufffd|Ã[\u0080-\u00bf]|â€[\u0080-\u2122]", target):
        yield "error", "encoding", "Broken characters: the text was saved with the wrong encoding."
    if _edges(source) != _edges(target):
        yield "warning", "whitespace", "Leading or trailing spaces or line breaks differ from the source."
    ends, should_end = _ending(target, lang), _ending(source)
    if ends != should_end and lang != "th":
        message = f"Ends with '{ends or 'no mark'}' but the source ends with '{should_end or 'no mark'}'."
        yield "info", "punctuation", message
    if not is_icu(source) and not entry.category:
        wanted, got = _numbers(plain_source), _numbers(plain_target)
        if wanted != got:
            there, here = ", ".join(wanted) or "none", ", ".join(got) or "none"
            yield "warning", "numbers", f"Numbers differ: {there} in the source, {here} here."
    yield from _length_problems(entry, target, plain_source.strip(), plain_target.strip(), options)
    yield from _term_problems(plain_source, plain_target, options.glossary)


def _is_language(plain: str, glossary: list[Term]) -> bool:
    """Whether words are left after the names that stay the same in every language."""
    for term in glossary:
        if not term.translated:
            plain = re.sub(re.escape(term.source), "", plain, flags=re.I)
    return re.search(r"[^\W\d_]{4,}", plain) is not None


def _length_problems(entry: Entry, target: str, source: str, plain: str, options: Options) -> Iterator[Problem]:
    if limit := options.limits.get(entry.key):
        if len(target) > limit:
            yield "error", "max-length", f"{len(target)} characters; the limit for this key is {limit}."
        return
    if is_icu(entry.source) or not source:
        return
    size, got = len(source), len(plain)
    ratio = next(r for top, r in LANGUAGES["expansion"] if size <= top)
    shortest = 0.12 if options.base in LANGUAGES["compact_scripts"] else 0.35
    if got > max(size * ratio, 12):
        yield "warning", "length", f"{got} characters against {size} in the source; it may not fit."
    elif size > 20 and got < size * shortest:
        yield "warning", "length", f"Only {got} characters against {size} in the source; text may be missing."


def _term_problems(source: str, target: str, glossary: list[Term]) -> Iterator[Problem]:
    if not glossary:
        return
    before, after = TermText(source), TermText(target)
    for term in glossary:
        if not before.has(term.source, False):
            continue
        if bad := next((f for f in term.forbidden if after.has(f, True)), None):
            message = f"'{bad}' is a forbidden translation of '{term.source}'. Use '{term.target}'."
            yield "error", "glossary", message
        elif not after.has(term.target, term.translated):
            yield "warning", "glossary", f"'{term.source}' should be translated as '{term.target}'."


def run_checks(catalog: Catalog, options: Options) -> list[Finding]:
    """The most severe findings come first."""
    found = [f for e in catalog.entries for f in check_entry(e, options)]
    found += _plural_findings(catalog, options)
    found += [Finding("warning", "extra", k, "This key does not exist in the source file.") for k in catalog.extra_keys]
    repeated = "This key appears more than once; only one value is used."
    found += [Finding("warning", "duplicate", k, repeated) for k in catalog.duplicate_keys]
    keys = {e.key for e in catalog.entries}
    unknown = "The limits file names a key that is not in the source."
    found += [Finding("info", "limits", k, unknown) for k in options.limits if k not in keys]
    return sorted(found, key=lambda f: SEVERITIES.index(f.severity))


def _plural_findings(catalog: Catalog, options: Options) -> Iterator[Finding]:
    rule = LANGUAGES["plurals"].get(options.base)
    if rule is None:
        if catalog.plural_groups or catalog.po_plurals or any(is_icu(e.source) for e in catalog.entries):
            message = f"No plural data for '{options.lang}', so plural forms were not checked."
            yield Finding("info", "plural", "(file)", message)
        return
    for key, forms in catalog.plural_groups:
        if key.endswith("_ordinal"):
            continue  # "1st, 2nd, 3rd" follows other rules, for which there is no data here.
        yield from _form_findings(rule, options.lang, key, forms)
    for entry in catalog.entries:
        if not entry.target or not is_icu(entry.source):
            continue
        try:
            branches = parse_icu(entry.target).branches
        except IcuError:
            continue  # Reported with the entry.
        for (_, kind), names in branches.items():
            if kind == "plural":
                forms = {n for n in names if not n.startswith("=")}
                yield from _form_findings(rule, options.lang, entry.key, forms, entry.target)
    if catalog.po_plurals:
        yield from _po_plural_findings(catalog, rule, options.lang)


def _form_findings(
    rule: Mapping[str, Any], lang: str, key: str, forms: set[str], icu: str | None = None
) -> Iterator[Finding]:
    required, allowed = rule["required"], {*rule["required"], *rule.get("optional", [])}
    if icu is not None:
        allowed.add("other")  # ICU needs this form in every language.
    if missing := [c for c in required if c not in forms]:
        message = f"Missing plural form for '{lang}': {', '.join(missing)}."
        yield Finding("error", "plural", key, message, target=icu or "")
    if unused := sorted(forms - allowed):
        yield Finding("warning", "plural", key, f"'{lang}' never uses: {', '.join(unused)}.", target=icu or "")


def _po_plural_findings(catalog: Catalog, rule: Mapping[str, Any], lang: str) -> Iterator[Finding]:
    usual, given = rule["gettext"], catalog.nplurals
    if given is None:
        yield Finding("warning", "plural", "(header)", "The PO header has no Plural-Forms line.")
    elif usual and given != usual:
        yield Finding("warning", "plural", "(header)", f"nplurals={given}, but '{lang}' normally uses {usual}.")
    expected = given or usual
    for key, line, count in catalog.po_plurals:
        if expected and count != expected:
            yield Finding("error", "plural", key, f"{count} plural form(s) given, {expected} needed.", line=line)

import json
import time
from typing import Any

import pytest

from foundation.domain.errors import InvalidInput
from products.localization_qa.domain.checks import MAX_FINDINGS, Finding, Options, check, load_limits, run_checks
from products.localization_qa.domain.formats import read_catalog, read_json_pair, read_po
from products.localization_qa.domain.placeholders import IcuError, parse_icu, tokens
from products.localization_qa.domain.review import Review, batch, verify
from products.localization_qa.domain.terms import Term, TermText, load_glossary
from products.localization_qa.module import DATA, load_example

DE_PO = (DATA / "de.po").read_text(encoding="utf-8")


def rules(source: dict[str, Any], target: dict[str, Any], lang: str = "de", **options: Any) -> list[str]:
    catalog = read_json_pair(json.dumps(source), json.dumps(target))
    return [f.rule for f in run_checks(catalog, Options(lang, **options))]


def request(**change: str) -> dict[str, Any]:
    return {"name": "de.json", "lang": "de", "target": "{}", "source": "{}", "glossary": "", "limits": ""} | change


def test_a_clean_translation_has_no_findings() -> None:
    source = {"a": "Hello {{ name }}, you owe %1$s (100%).", "b": ["Yes"], "c": "<br/>Line"}
    assert rules(source, {"a": "Hallo {{name}}, du schuldest %1$s (100%).", "b": ["Ja"], "c": "<br>Zeile"}) == []


@pytest.mark.parametrize("source,target,rule", [
    ("Hi {name}", "Hallo {nmae}", "placeholder"),
    ("Hi %(user)s", "Hallo", "placeholder"),
    ("%s has %d", "%d hat %s", "placeholder-order"),
    ("<b>Now</b>", "<b>Jetzt", "markup"),
    ("Hello", "", "empty"),
    ("Hello there", "Hello there", "untranslated"),
    ("Total: ", "Summe:", "whitespace"),
    ("Pay in 14 days", "Zahlen in 41 Tagen", "numbers"),
    ("Café", "CafÃ©", "encoding"),
    ("Your password was changed yesterday", "Kennwort", "length"),
    ("Sure?", "Sicher", "punctuation"),
])
def test_single_problems(source: str, target: str, rule: str) -> None:
    assert rule in rules({"k": source}, {"k": target})


def test_a_percent_sign_in_prose_is_not_a_placeholder() -> None:
    assert not tokens("100% sure, 50%discount, 5 %% off") and tokens("%05.2f %-3d") == {"%05.2f": 1, "%-3d": 1}


def test_numbers_and_question_marks_of_other_scripts() -> None:
    assert rules({"k": "Pay in 14 days?"}, {"k": "ادفع خلال ١٤ يومًا؟"}, "ar") == []
    assert "numbers" in rules({"k": "Pay in 14 days?"}, {"k": "ادفع خلال ١٥ يومًا؟"}, "ar")
    assert rules({"k": "Are you sure?"}, {"k": "Είστε βέβαιοι;"}, "el") == []


def test_missing_extra_and_duplicate_keys() -> None:
    catalog = read_json_pair('{"a":"x","a":"y","b":"z","c.d":"1","c":{"d":"2"}}', '{"a":"q","e":"w"}')
    found = {(f.rule, f.key) for f in run_checks(catalog, Options("de"))}
    assert {("missing", "b"), ("extra", "e"), ("duplicate", "a (source)"), ("duplicate", "c.d (source)")} <= found


def test_plural_forms_depend_on_the_language() -> None:
    source = {"n_one": "{{count}} day", "n_other": "{{count}} days"}
    assert "plural" in rules(source, {"n_one": "{{count}} день", "n_other": "{{count}} дня"}, "ru")
    three = {"n_one": "{{count}} день", "n_few": "{{count}} дня", "n_many": "{{count}} дней"}
    assert rules(source, three, "ru") == [] and rules(source, {"n_other": "{{count}}日"}, "ja") == []
    assert rules(source, {"n_one": "Ein Tag", "n_other": "{{count}} Tage"}) == []
    assert rules(source, {"n_one": "Ein Tag", "n_other": "Tage"}) == ["placeholder"]


def test_one_is_also_21_in_russian_so_the_number_must_stay() -> None:
    source = {"n_one": "{{count}} day", "n_other": "{{count}} days"}
    target = {"n_one": "Один день", "n_few": "{{count}} дня", "n_many": "{{count}} дней"}
    assert rules(source, target, "ru") == ["placeholder"]


def test_icu_parsing() -> None:
    icu = parse_icu("{n, plural, =0 {none} one {# by {who}} other {it''s '{'x'}' #}} {g, select, a {A} other {B}}")
    assert icu.args == {"n", "who", "g"} and icu.branches[("n", "plural")] == {"=0", "one", "other"}
    deep = "x"
    for _ in range(12):
        deep = "{n, plural, other {" + deep + "}}"
    for bad in ("{n, plural, one {x}", "{n, plural, one {x}}", "a } b", deep):
        with pytest.raises(IcuError):
            parse_icu(bad)


def test_icu_checks() -> None:
    source = "{n, plural, one {# day} other {# days}}"
    assert rules({"k": source}, {"k": "{n, plural, one {# Tag} other {# Tage}}"}) == []
    assert "plural" in rules({"k": source}, {"k": "{n, plural, one {# dzień} other {# dni}}"}, "pl")
    assert "placeholder" in rules({"k": source}, {"k": "{m, plural, one {# Tag} other {# Tage}}"})
    target = "{g, select, männlich {Er} other {Sie}}"
    assert "icu-structure" in rules({"k": "{g, select, male {He} other {They}}"}, {"k": target})


def test_glossary_forbidden_missing_and_inflected_terms() -> None:
    terms = load_glossary("source,target,forbidden\ninvoice,Rechnung,Faktura;Beleg\n")
    assert rules({"k": "Invoices sent"}, {"k": "Rechnungen gesendet"}, glossary=terms) == []
    assert rules({"k": "Invoice sent"}, {"k": "Faktura gesendet"}, glossary=terms) == ["glossary"]
    assert TermText("посылок нет").has("посылка", True) and not TermText("voice").has("invoice", False)
    assert TermText("KÖLNER STRASSE").has("Kölner", False) and TermText("請求書です").has("請求書", True)
    assert rules({"k": "Parcelo"}, {"k": "Parcelo"}, glossary=[Term("Parcelo", "Parcelo")]) == []
    for bad in ("a,b\n1,2\n", "source,target\n" + "x" * 201 + ",y\n", "source,target\n" + "a,b\n" * 1001):
        with pytest.raises(InvalidInput):
            load_glossary(bad)


def test_length_limits() -> None:
    assert rules({"b": "Save"}, {"b": "Speichern"}, limits={"b": 8}) == ["max-length"]
    for bad in ("[", "[1]", '{"a": 0}', '{"a": true}', "[" * 100_000):
        with pytest.raises(InvalidInput):
            load_limits(bad)


def test_the_po_example() -> None:
    found = {f.rule: f for f in run_checks(read_po(DE_PO), Options("de"))}
    assert {"placeholder-order", "plural", "fuzzy", "empty"} <= set(found)
    assert found["placeholder-order"].line == 7 and found["fuzzy"].key == "menu | Open"


def test_po_escapes_long_strings_and_errors() -> None:
    [entry] = read_po('msgid "a\\n"\r\n"\\"b\\" c:\\\\d\u2028"\r\nmsgstr "x"\r\n').entries
    assert entry.source == 'a\n"b" c:\\d\u2028'
    long = f'msgid "a"\nmsgstr "{"x" * 20_001}"'
    for bad in ("nonsense", 'msgid "open', '"stray"', "", 'msgid "a"\nmsgid "b"', long):
        with pytest.raises(InvalidInput):
            read_po(bad)


@pytest.mark.parametrize("bad", [
    "{", "[]", '{"a":' * 5000, '{"a":' * 60 + '"x"' + "}" * 60, json.dumps({"a": "x" * 20_001}),
    json.dumps({"k" * 1001: "x"}), '{"a": "\\ud800"}', '{"a": "\\u0000"}',
    json.dumps({str(i): "x" for i in range(20_001)}),
])
def test_json_that_cannot_be_checked(bad: str) -> None:
    with pytest.raises(InvalidInput):
        read_catalog("de.json", bad, '{"a": "x"}')
    with pytest.raises(InvalidInput):
        read_catalog("de.json", '{"a": "x"}', " ")


def test_the_example_and_too_many_findings() -> None:
    example = load_example().model_dump()
    report = check(example)
    found = {f["rule"] for f in report["findings"]}
    assert {"placeholder", "icu-syntax", "markup", "max-length", "extra", "glossary"} <= found
    assert report["left_out"] == 0
    many = check(request(source=json.dumps({str(i): "Hello" for i in range(2100)}), target='{"0": "Hello"}'))
    assert len(many["findings"]) == MAX_FINDINGS and many["left_out"] == 100
    assert all(f["severity"] == "error" for f in many["findings"])


def test_a_long_text_is_shortened_but_still_counts_for_the_fingerprint() -> None:
    one, two = (Finding("error", "empty", "k", "m", "x" * 5000 + end) for end in "ab")
    assert len(one.stored("de")["source"]) == 1000 and one.fingerprint("de") != two.fingerprint("de")


@pytest.mark.parametrize("target", ["Summe: {total}", "Summe:", "Summe: {totl, number}"])
def test_formatted_arguments_are_placeholders(target: str) -> None:
    assert "placeholder" in rules({"k": "Total: {total, number}"}, {"k": target})
    assert rules({"k": "On {day, date, short}"}, {"k": "Am {day,date,medium}"}) == []


def test_ordinal_forms_are_not_held_against_the_plural_rules() -> None:
    source = {f"p_ordinal_{c}": "{{count}}." for c in ("one", "two", "few", "other")}
    assert rules(source, {"p_ordinal_other": "{{count}}."}) == []


def test_one_is_also_21_in_latvian_and_a_full_stop_has_many_shapes() -> None:
    source = {"n_one": "{{count}} day", "n_other": "{{count}} days"}
    assert "placeholder" in rules(source, {"n_one": "Viena diena", "n_other": "{{count}} dienas"}, "lv")
    assert "punctuation" not in rules({"k": "It is saved."}, {"k": "محفوظ ہو گیا۔"}, "ur")


HOSTILE = ["{", "{{", "$t(", "%(a)", "<a ", "%0", "%", "'{", "a ", " ", "{n, plural, other {", "0", "Ã"]


@pytest.mark.parametrize("piece", HOSTILE)
def test_hostile_strings_are_read_in_linear_time(piece: str) -> None:
    text = json.dumps({f"k{i}": "%(a)" + piece * (19_000 // len(piece)) for i in range(20)})
    glossary = "source,target\n" + "".join(f"aa{i} bb,cc{i} dd\n" for i in range(200))
    started = time.process_time()
    check(request(source=text, target=text, glossary=glossary))
    assert time.process_time() - started < 6


def test_a_po_string_on_very_many_lines() -> None:
    started = time.process_time()
    with pytest.raises(InvalidInput, match="longer than"):
        read_po('msgid ""\n' + '"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"\n' * 100_000)
    assert time.process_time() - started < 3


def test_ai_comments_need_a_real_string_and_quote_and_a_usable_suggestion() -> None:
    entries = read_json_pair('{"a":"Delete {n} files"}', '{"a":"{n} Dateien speichern"}').entries

    def issue(number: int, quote: str, suggestion: str) -> dict[str, Any]:
        return {
            "id": number, "category": "mistranslation", "severity": "error", "target_quote": quote,
            "explanation": "means save", "suggestion": suggestion,
        }

    answers = [
        issue(0, "speichern", "{n} Dateien löschen"), issue(0, "löschen", ""), issue(7, "speichern", ""),
        issue(0, "speichern", "Dateien löschen"),
    ]
    found, rejected = verify(Review.model_validate({"issues": answers}), entries, "de")
    assert [f.suggestion for f in found] == ["{n} Dateien löschen", ""] and len(rejected) == 3


def test_review_batches_cover_every_translated_string_once() -> None:
    source = {str(i): "Hello there " * 300 for i in range(100)}
    target = source | {str(i): "Hallo " * 300 for i in range(90)}
    files, start, seen = request(source=json.dumps(source), target=json.dumps(target)), 0, []
    while start < (found := batch(files | {"start": start}))["total"]:
        seen += [e["key"] for e in found["entries"]]
        start += len(found["entries"])
    assert sorted(seen, key=int) == [str(i) for i in range(90)]

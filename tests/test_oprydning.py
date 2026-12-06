"""Oprydning 6.12.2026: ordlisten genbruges i serier, og batch-bidderne får engelsk sammenhæng."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

from oversaetter import ordliste
from oversaetter.config import Config
from oversaetter.oversaet import Glossary, build_user


def previous() -> ordliste.Wordlist:
    return ordliste.Wordlist(
        terms=[
            {"en": "Big Mike", "da": "Store Mike", "note": "øgenavn"},
            {"en": "Dark Army", "da": "Dark Army", "note": "name, keep"},
        ],
        address=[{"who": "Elliot", "to": "Price", "form": "du"}],
        tone="mørk thriller",
    )


def reply(data: dict) -> SimpleNamespace:
    return SimpleNamespace(text=json.dumps(data), input_tokens=900, output_tokens=40, stop="ok")


# --- nye navne -----------------------------------------------------------------------------------------
def test_new_names_ignores_known_names_and_noise():
    names = {"Mike", "Army", "Elliot", "Price's", "Zelda", "Zelda's", "I've", "'cause", "FBI", "Mr", "October"}
    names |= {"Sundays", "Tribeca", "Jacobs'"}
    assert ordliste.new_names(names, previous()) == ["Jacobs", "Tribeca", "Zelda"]


def test_new_names_knows_the_danish_form_too():
    wl = ordliste.Wordlist(terms=[{"en": "Tehran", "da": "Teheran", "note": "sted"}])
    assert ordliste.new_names({"Teheran", "Tehran"}, wl) == []


# --- ordliste-kaldet -----------------------------------------------------------------------------------
def test_no_call_when_the_episode_has_no_new_names(caplog):
    calls = []
    with caplog.at_level(logging.INFO, logger="oversaetter"):
        wl = ordliste.build(lambda *a: calls.append(a), ["Big Mike is here."], None, previous(), names={"Mike"})
    assert calls == []
    assert wl.terms == previous().terms and wl.address == previous().address and wl.tone == "mørk thriller"
    assert wl.input_tokens == 0 and wl.output_tokens == 0 and wl.cost == 0.0
    assert any("uden nyt kald" in rec.message for rec in caplog.records)


def test_update_call_asks_only_for_the_new_and_keeps_the_series_terms():
    seen = {}

    def ask(system, user, schema):
        seen.update(system=system, user=user)
        return reply({"terms": [{"en": "Zelda", "da": "Zelda", "note": "name, keep"}], "address": [], "tone": ""})

    usage = []
    wl = ordliste.build(
        ask, ["Zelda met Big Mike."], None, previous(), lambda i, o: usage.append((i, o)), names={"Zelda", "Mike"}
    )
    assert seen["system"].startswith(ordliste.PROMPT) and seen["system"].endswith(ordliste.UPDATE_RULE)
    assert "Names in this episode that are not in previous_glossary: Zelda" in seen["user"]
    assert "previous_glossary (earlier episodes of this series)" in seen["user"]
    assert [t["en"] for t in wl.terms] == ["Zelda", "Big Mike", "Dark Army"]
    assert wl.address == previous().address and wl.tone == "mørk thriller"
    assert usage == [(900, 40)]


def test_update_call_with_nothing_new_keeps_the_series_glossary():
    wl = ordliste.build(
        lambda *a: reply({"terms": [], "address": [], "tone": ""}), ["Zelda."], None, previous(), names={"Zelda"}
    )
    assert wl.terms == previous().terms and wl.tone == "mørk thriller"


def test_without_names_the_whole_glossary_is_made_as_before():
    seen = {}

    def ask(system, user, schema):
        seen.update(system=system, user=user)
        return reply({"terms": [{"en": "Run", "da": "Løb", "note": ""}], "address": [], "tone": "ny"})

    wl = ordliste.build(ask, ["Run."], None, previous())
    assert seen["system"] == ordliste.PROMPT and "Names in this episode" not in seen["user"]
    assert [t["en"] for t in wl.terms] == ["Run", "Big Mike", "Dark Army"] and wl.tone == "ny"


def test_first_episode_gets_the_full_call_even_with_names():
    seen = {}

    def ask(system, user, schema):
        seen.update(system=system)
        return reply({"terms": [], "address": [], "tone": ""})

    ordliste.build(ask, ["Zelda."], None, None, names={"Zelda"})
    assert seen["system"] == ordliste.PROMPT
    ordliste.build(ask, ["Zelda."], None, ordliste.Wordlist(), names={"Zelda"})
    assert seen["system"] == ordliste.PROMPT


# --- indstillingen -------------------------------------------------------------------------------------
def test_glossary_reuse_is_on_by_default_and_can_be_switched_off():
    assert Config().glossary_reuse is True
    assert Config.from_env({"GLOSSARY_REUSE": "false"}).glossary_reuse is False


# --- sammenhæng og ordlistepar -------------------------------------------------------------------------
def test_context_before_keeps_english_when_danish_is_missing():
    en = [f"Line {i}." for i in range(1, 9)]
    da = ["Linje 1.", "Linje 2.", None, None, None, None, None, None]
    payload = json.loads(build_user(en, da, 4, 8, []).split("\n\n", 1)[1])
    assert payload["context_before"] == [
        {"i": 1, "en": "Line 1.", "da": "Linje 1."},
        {"i": 2, "en": "Line 2.", "da": "Linje 2."},
        {"i": 3, "en": "Line 3."},
        {"i": 4, "en": "Line 4."},
    ]


def test_pairs_without_range_are_unchanged():
    en = ["Hello, JD.", "x one.", "x two.", "x three.", "x four.", "x five.", "x six.", "x seven."]
    da = [f"Dansk {i}" for i in range(1, 9)]
    g = Glossary(en)
    assert g.pairs(en, da, 7, 2, set()) == [{"en": "Hello, JD.", "da": "Dansk 1"}]
    assert g.pairs(en, da, 7, 2, set(), 8) == []  # JD nævnes ikke i bidden

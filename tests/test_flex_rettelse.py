"""oversaet-test 7.12.2026: Googles Flex-takst, Gemini 4-priser, cachede tokens og --rettelse. Ingen rigtige kald."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from oversaetter.config import FLEX_FACTOR, model_price
from oversaetter.oversaet import TierClient, ask_model, run_translate_test
from oversaetter.srt import read_file
from tests.helpers import cfg
from tests.test_oversaet import FakeProvider, request_payload, translations
from tests.test_trin_b5 import FakeClock, write_long

MODEL = "gemini-4-hydrogen"
LONG = "Denne danske linje om ting 3 er alt for lang til at stå på en enkelt linje"


def answer(kwargs) -> str:
    """Oversættelsen, hvor replik 3 er for lang - og rettelsen, når der spørges i rettelsesrunden."""
    user = kwargs["messages"][-1]["content"]
    if user.startswith("Fix only"):
        return '```json\n{"fixes": [{"i": 3, "da": "Ting 3 er kort."}]}\n```'
    lines = [{"i": x["i"], "da": LONG if x["i"] == 3 else f"Dansk {x['i']}"} for x in request_payload(kwargs)["lines"]]
    return json.dumps({"lines": lines})


def test_prices_for_gemini_4():
    assert model_price(MODEL, 1_000_000, 100_000) == pytest.approx(1.5 + 0.75)
    assert model_price("gemini-4-neon", 1_000_000, 100_000) == pytest.approx(3.0 + 1.5)
    # cachet input 5 %, Flex halv pris
    assert model_price(MODEL, 0, 0, cache_read=1_000_000) == pytest.approx(0.075)
    assert model_price(MODEL, 1_000_000, 100_000, factor=FLEX_FACTOR) == pytest.approx(1.125)


def test_cached_tokens_are_split_from_the_prompt_tokens():
    class Cached(FakeProvider):
        def create(self, **kwargs):
            r = super().create(**kwargs)
            r.usage.prompt_tokens_details = SimpleNamespace(cached_tokens=600)
            return r

    reply = ask_model("gemini", Cached("gemini", lambda k: "{}"), MODEL, "low", "s", "u")
    assert (reply.input_tokens, reply.cache_read) == (400, 600)


def test_tier_client_adds_the_service_tier_and_remembers_the_answer():
    fake = FakeProvider("gemini", lambda k: "{}")
    real = fake.create

    def create(**kwargs):
        r = real(**kwargs)
        r.service_tier = "flex"
        return r

    fake.chat.completions = SimpleNamespace(create=create)
    tier = TierClient(fake, "flex")
    ask_model("gemini", tier, MODEL, "low", "s", "u")
    assert fake.requests[0]["service_tier"] == "flex" and tier.seen == {"flex"}


class RawProvider(FakeProvider):
    """Som den rigtige klient: with_raw_response giver svarhoveder, og parse() giver selve svaret."""

    def __init__(self, tiers, respond=translations):
        super().__init__("gemini", respond)
        self.tiers = list(tiers)
        plain = self.create

        def raw_create(**kwargs):
            headers = {"x-gemini-service-tier": self.tiers.pop(0)} if self.tiers else {}
            return SimpleNamespace(headers=headers, parse=lambda: plain(**kwargs))

        self.chat.completions = SimpleNamespace(create=plain, with_raw_response=SimpleNamespace(create=raw_create))


def test_tier_client_reads_the_tier_from_the_response_header():
    fake = RawProvider(["flex"], lambda k: "{}")
    tier = TierClient(fake, "flex")
    ask_model("gemini", tier, MODEL, "low", "s", "u")
    assert fake.requests[0]["service_tier"] == "flex"
    assert (tier.seen, tier.calls, tier.said(), tier.mismatch()) == ({"flex"}, 1, "flex i 1 af 1 svar", False)


def test_report_shows_the_header_and_warns_when_google_used_another_tier(tmp_path, capsys):
    en, out = write_long(tmp_path, 60), str(tmp_path / "ud.srt")
    fake, clock = RawProvider(["flex", "standard"]), FakeClock()
    assert (
        run_translate_test(cfg(), en, out, "gemini", MODEL, "low", client=fake, clock=clock, service_tier="flex") == 0
    )
    report = capsys.readouterr().out
    assert "Google svarede: flex i 1 af 2 svar, standard i 1 af 2 svar" in report
    assert "OBS: Google brugte en anden takst end flex" in report


def test_report_has_no_warning_when_all_answers_are_flex(tmp_path, capsys):
    en, out = write_long(tmp_path, 60), str(tmp_path / "ud.srt")
    fake, clock = RawProvider(["flex", "flex"]), FakeClock()
    assert (
        run_translate_test(cfg(), en, out, "gemini", MODEL, "low", client=fake, clock=clock, service_tier="flex") == 0
    )
    report = capsys.readouterr().out
    assert "Google svarede: flex i 2 af 2 svar" in report and "OBS: Google brugte" not in report


def test_flex_run_reports_half_price(tmp_path, capsys):
    en, out = write_long(tmp_path, 60), str(tmp_path / "ud.srt")
    fake, clock = FakeProvider("gemini", translations, inp=1_000_000, out=100_000), FakeClock()
    code = run_translate_test(cfg(), en, out, "gemini", MODEL, "low", client=fake, clock=clock, service_tier="flex")
    assert code == 0
    assert all(r["service_tier"] == "flex" for r in fake.requests) and len(fake.requests) == 2
    report = capsys.readouterr().out
    # 2 kald a (1.000.000*1,5 + 100.000*7,5) / 1e6 = 2,25 -> 4,5 -> halv pris 2,25
    assert "Pris: 2.2500 USD" in report
    assert "Takst: flex (prisen er regnet med 50% af listeprisen); Google svarede: ikke oplyst (hverken" in report
    assert "takst flex" in report


def test_service_tier_is_only_for_gemini(tmp_path, caplog):
    en, out = write_long(tmp_path, 10), str(tmp_path / "ud.srt")
    fake = FakeProvider("anthropic", translations)
    assert run_translate_test(cfg(), en, out, "anthropic", "claude-opus-5-5", client=fake, service_tier="flex") == 2
    assert fake.requests == [] and "--service-tier virker kun med --provider gemini" in caplog.text


def test_fix_round_with_gemini_fixes_the_file_and_is_priced(tmp_path, capsys):
    en, out = write_long(tmp_path, 10), str(tmp_path / "ud.srt")
    fake, clock = FakeProvider("gemini", answer, inp=1_000_000, out=100_000), FakeClock()
    code = run_translate_test(cfg(), en, out, "gemini", MODEL, "low", client=fake, clock=clock, fix_round=True)
    assert code == 0
    assert len(fake.requests) == 2  # oversættelsen og rettelsesrunden
    fix_call = fake.requests[1]
    assert fix_call["reasoning_effort"] == "low" and fix_call["model"] == MODEL
    assert "senior editor of Danish subtitles" in fix_call["messages"][0]["content"]
    assert read_file(out)[2].text == "Ting 3 er kort."  # filen er skrevet igen med rettelsen
    report = capsys.readouterr().out
    assert "Rettelsesflag fra kontrollen: 1 (" in report and "line_too_long=1" in report
    assert "Rettelsesrunde: 1 af 1 flagede replikker rettet, 2.2500 USD (tokens ind 1000000, ud 100000)" in report
    assert "Rettelsesflag efter rettelsesrunden: 0" in report
    assert f"#3 før: {LONG}" in report and "#3 nu:  Ting 3 er kort." in report
    assert "Pris: 4.5000 USD" in report  # oversættelse 2,25 + rettelsesrunde 2,25


def test_fix_round_without_flags_is_not_run(tmp_path, capsys):
    en, out = write_long(tmp_path, 10), str(tmp_path / "ud.srt")
    fake = FakeProvider("gemini", translations)
    assert run_translate_test(cfg(), en, out, "gemini", MODEL, client=fake, clock=FakeClock(), fix_round=True) == 0
    assert len(fake.requests) == 1
    assert "Rettelsesrunde: ingen flagede replikker - ikke kørt" in capsys.readouterr().out


def test_fix_round_with_anthropic_uses_the_schema_as_in_production(tmp_path, capsys):
    def claude(kwargs):
        if kwargs["messages"][-1]["content"].startswith("Fix only"):
            return '{"fixes": [{"i": 3, "da": "Ting 3 er kort."}]}'
        return answer(kwargs)

    en, out = write_long(tmp_path, 10), str(tmp_path / "ud.srt")
    fake = FakeProvider("anthropic", claude)
    code = run_translate_test(
        cfg(), en, out, "anthropic", "claude-opus-5-5", "low", client=fake, clock=FakeClock(), fix_round=True
    )
    assert code == 0 and read_file(out)[2].text == "Ting 3 er kort."
    assert fake.requests[1]["output_config"]["format"]["type"] == "json_schema"
    assert "Rettelsesrunde: 1 af 1 flagede replikker rettet" in capsys.readouterr().out


# --- 7.12.2026: --ekstra navne og register (efter blindtesten på Snatch) ---------------------------------
def test_extra_navne_keeps_nicknames_in_the_glossary_prompt_only_when_asked(tmp_path):
    from oversaetter import ordliste

    assert ordliste.prompt() == ordliste.PROMPT and "would otherwise miss the point" in ordliste.PROMPT
    kept = ordliste.prompt(True)
    assert "CALLED BY" in kept and "would otherwise miss the point" not in kept
    seen = []

    def ask(system, user, schema):
        seen.append(system)
        raise RuntimeError("stop")

    ordliste.build(ask, ["Hello Dutch."], None, None, keep_nicknames=True)
    ordliste.build(ask, ["Hello Dutch."], None, None)
    assert "CALLED BY" in seen[0] and "CALLED BY" not in seen[1]


def test_extra_register_adds_the_rule_to_the_fix_round_only_when_asked(tmp_path, capsys):
    from oversaetter.direct import FIX_REGISTER_RULE

    for extras, wanted in ((("register",), True), ((), False)):
        en, out = write_long(tmp_path, 60), str(tmp_path / f"ud{int(wanted)}.srt")
        fake, clock = FakeProvider("gemini", answer), FakeClock()
        code = run_translate_test(
            cfg(), en, out, "gemini", MODEL, "low", client=fake, clock=clock, fix_round=True, extras=extras
        )
        assert code == 0
        fix_calls = [r for r in fake.requests if r["messages"][-1]["content"].startswith("Fix only")]
        assert fix_calls and (FIX_REGISTER_RULE in fix_calls[0]["messages"][0]["content"]) is wanted

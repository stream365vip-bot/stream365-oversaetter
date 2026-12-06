"""Forsøg med Sonnet (5.12.2026): oversaet-test --ekstra think,idiom,examples. Driften er uændret."""

from __future__ import annotations

import json
from types import SimpleNamespace

from oversaetter.oversaet import (
    IDIOM_EXAMPLES,
    IDIOM_RULE,
    SYSTEM_PROMPT_V4,
    THINK_LINE,
    anthropic_reply,
    build_system,
    run_translate_test,
)
from tests.helpers import cfg, system_text
from tests.test_forbedringer import write_en
from tests.test_oversaet import FakeProvider, request_payload


def test_without_extras_the_instruction_is_unchanged():
    assert build_system("v4", "anthropic") == SYSTEM_PROMPT_V4
    assert build_system("v4", "anthropic", extras=()) == SYSTEM_PROMPT_V4


def test_extras_are_added_and_the_think_line_is_last():
    full = build_system("v4", "anthropic", "Film context: X", None, ("think", "idiom", "examples"))
    assert IDIOM_RULE in full and IDIOM_EXAMPLES in full
    assert full.index(IDIOM_RULE) < full.index(IDIOM_EXAMPLES) < full.index("Film context: X")
    assert full.endswith(THINK_LINE)
    only_idiom = build_system("v4", "anthropic", extras=("idiom",))
    assert IDIOM_RULE in only_idiom and IDIOM_EXAMPLES not in only_idiom and THINK_LINE not in only_idiom


def test_reply_notices_a_thinking_block():
    usage = SimpleNamespace(input_tokens=1, output_tokens=2, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    text = SimpleNamespace(type="text", text="{}")
    think = SimpleNamespace(type="thinking", thinking="")
    assert anthropic_reply(SimpleNamespace(content=[think, text], stop_reason="end_turn", usage=usage)).thinking
    assert not anthropic_reply(SimpleNamespace(content=[text], stop_reason="end_turn", usage=usage)).thinking
    assert anthropic_reply(SimpleNamespace(content=[think, text], stop_reason="end_turn", usage=usage)).text == "{}"


def answer(kwargs):
    return json.dumps({"lines": [{"i": x["i"], "da": f"Dansk {x['i']}"} for x in request_payload(kwargs)["lines"]]})


def test_ekstra_reaches_the_model_and_the_report(tmp_path, capsys):
    en = write_en(tmp_path)
    fake = FakeProvider("anthropic", answer)
    out = str(tmp_path / "ud.srt")
    extras = ("think", "idiom")
    assert run_translate_test(cfg(), en, out, "anthropic", "m", client=fake, prompt="v4", extras=extras) == 0
    system = system_text(fake.requests[0]["system"])
    assert IDIOM_RULE in system and system.endswith(THINK_LINE) and IDIOM_EXAMPLES not in system
    report = capsys.readouterr().out
    assert "ekstra think+idiom" in report and "Tænkning: 0 af" in report


def test_without_ekstra_the_report_and_the_request_are_as_before(tmp_path, capsys):
    en = write_en(tmp_path)
    fake = FakeProvider("anthropic", answer)
    assert run_translate_test(cfg(), en, str(tmp_path / "ud.srt"), "anthropic", "m", client=fake, prompt="v4") == 0
    assert system_text(fake.requests[0]["system"]) == SYSTEM_PROMPT_V4
    report = capsys.readouterr().out
    assert ", ekstra " not in report and "Tænkning" not in report


def test_unknown_ekstra_stops_before_any_call(tmp_path):
    en = write_en(tmp_path)
    fake = FakeProvider("anthropic", answer)
    assert run_translate_test(cfg(), en, str(tmp_path / "ud.srt"), "anthropic", "m", client=fake, extras=("x",)) == 2
    assert fake.requests == []


# --- 6.12.2026: tænke-tokens for Gemini og de laveste tænkeniveauer -----------------------------------
def _openai_response(prompt, completion, total, reasoning=None):
    usage = SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total)
    if reasoning is not None:
        usage.completion_tokens_details = SimpleNamespace(reasoning_tokens=reasoning)
    msg = SimpleNamespace(content="{}")
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=usage)


class _OneReply:
    def __init__(self, response):
        self.response, self.kwargs = response, None
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def test_gemini_reply_counts_thinking_tokens():
    from oversaetter.oversaet import ask_model

    told = ask_model("gemini", _OneReply(_openai_response(100, 40, 200, reasoning=60)), "m", "low", "s", "u")
    assert (told.input_tokens, told.output_tokens, told.think_tokens) == (100, 100, 60)
    inferred = ask_model("gemini", _OneReply(_openai_response(100, 40, 190)), "m", "low", "s", "u")
    assert (inferred.output_tokens, inferred.think_tokens) == (90, 50)
    none = ask_model("gemini", _OneReply(_openai_response(100, 40, 140)), "m", "low", "s", "u")
    assert (none.output_tokens, none.think_tokens) == (40, 0)


def test_effort_none_is_sent_to_gemini_and_the_report_shows_thinking_tokens(tmp_path, capsys):
    client = _OneReply(_openai_response(1, 1, 2))
    from oversaetter.oversaet import ask_model

    ask_model("gemini", client, "m", "none", "s", "u")
    assert client.kwargs["reasoning_effort"] == "none"

    en = write_en(tmp_path)
    fake = FakeProvider("gemini", answer)
    assert run_translate_test(cfg(), en, str(tmp_path / "ud.srt"), "gemini", "m", client=fake, effort="none") == 0
    assert "Tænke-tokens: 0 af" in capsys.readouterr().out


def test_nothink_drops_the_think_first_line_for_gemini_only():
    from oversaetter.oversaet import THINK_FIRST

    assert THINK_FIRST in build_system("v4", "gemini")
    assert THINK_FIRST not in build_system("v4", "gemini", extras=("nothink",))
    assert build_system("v4", "gemini", extras=("nothink",)) == SYSTEM_PROMPT_V4
    assert build_system("v4", "anthropic", extras=("nothink",)) == SYSTEM_PROMPT_V4


def test_nothink_reaches_gemini_in_the_test_mode(tmp_path, capsys):
    from oversaetter.oversaet import THINK_FIRST

    en = write_en(tmp_path)
    fake = FakeProvider("gemini", answer)
    out = str(tmp_path / "ud.srt")
    assert run_translate_test(cfg(), en, out, "gemini", "m", client=fake, prompt="v4", extras=("nothink",)) == 0
    assert THINK_FIRST not in json.dumps(fake.requests[0], ensure_ascii=False, default=str)
    report = capsys.readouterr().out
    assert "ekstra nothink" in report and "Tænke-tokens:" in report and "tænkeblok" not in report

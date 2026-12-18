"""8.12.2026: forsøg med at gøre Opus billigere i oversaet-test: tænke-tokens, --ekstra direkte/cache1h/alt-batch,
--ordliste-model og tael-format."""

import json
from types import SimpleNamespace

from oversaetter.oversaet import (
    DIRECT_LINE,
    BatchApi,
    anthropic_params,
    anthropic_reply,
    build_system,
    count_formats,
    run_translate_test,
    translate_all,
)
from tests.helpers import cfg
from tests.test_oversaet import english, translations
from tests.test_trin_b5 import direct_firsts, make, write_long


def test_anthropic_thinking_tokens_are_read():
    usage = SimpleNamespace(input_tokens=10, output_tokens=50, output_tokens_details=SimpleNamespace(thinking_tokens=7))
    reply = anthropic_reply(SimpleNamespace(usage=usage, content=[SimpleNamespace(type="text", text="{}")]))
    assert reply.think_tokens == 7 and reply.output_tokens == 50


def test_direkte_line_and_1h_cache():
    assert build_system("v4", "anthropic", extras=("direkte",)).endswith(DIRECT_LINE)
    assert DIRECT_LINE not in build_system("v4", "anthropic")
    one_hour = anthropic_params("m", "low", "sys", "u", cache="1h")["system"][0]["cache_control"]
    assert one_hour == {"type": "ephemeral", "ttl": "1h"}
    assert anthropic_params("m", "low", "sys", "u", cache=True)["system"][0]["cache_control"] == {"type": "ephemeral"}


def test_alt_batch_puts_bid_1_in_the_batch_too():
    fake, clock = make(translations)
    api = BatchApi(fake, 90, sleep=clock.sleep, clock=clock)
    res = translate_all(
        english(200),
        "anthropic",
        fake,
        "claude-opus-5-5",
        None,
        50,
        60.0,
        batch_api=api,
        cache=True,
        first_direct=False,
    )
    assert direct_firsts(fake) == []
    assert [r["custom_id"] for r in fake.batches.requests] == ["1", "2", "3", "4"]
    assert res.da == [f"Dansk {i + 1}" for i in range(200)]


def test_report_with_cache1h_and_alt_batch(tmp_path, capsys):
    en, out = write_long(tmp_path, 120), str(tmp_path / "ud.srt")
    fake, clock = make(translations, inp=1_000_000, out=100_000, cache_write=200_000)
    code = run_translate_test(
        cfg(prompt_cache=True),
        en,
        out,
        "anthropic",
        "claude-opus-5-5",
        client=fake,
        clock=clock,
        sleep=clock.sleep,
        batch_api=True,
        extras=("cache1h", "alt-batch", "direkte"),
    )
    assert code == 0
    report = capsys.readouterr().out
    assert "Batch: 3 bidder sendt, 3 lykkedes" in report
    # 3 x 200.000 cache-skriv i batch til halv pris: 600.000 x 0,5 x 4 USD x 0,75 / 1e6 = 0,9
    assert "Cache 1 time: skrivning regnet til 2x inputpris (+0.9000 USD i prisen)" in report
    params = fake.batches.requests[0]["params"]
    assert params["system"][0]["cache_control"]["ttl"] == "1h" and DIRECT_LINE in params["system"][0]["text"]


def test_glossary_model_override(tmp_path, capsys):
    from tests.test_oversaet import FakeProvider

    seen = []

    def answer(kwargs):
        seen.append(kwargs["model"])
        if "glossary" in json.dumps(kwargs.get("output_config", {})) or "terms" in json.dumps(
            kwargs.get("output_config", {})
        ):
            return json.dumps({"terms": [], "address": []})
        return translations(kwargs)

    en, out = write_long(tmp_path, 60), str(tmp_path / "ud.srt")
    fake = FakeProvider("anthropic", answer)
    run_translate_test(
        cfg(), en, out, "anthropic", "claude-opus-5-5", glossary=True, client=fake, glossary_model="claude-haiku-5-5"
    )
    assert seen[0] == "claude-haiku-5-5" and "claude-opus-5-5" in seen[1:]
    assert "ordliste med claude-haiku-5-5" in capsys.readouterr().out


def test_count_formats(tmp_path):
    da = tmp_path / "da.srt"
    da.write_text("1\n00:00:01,000 --> 00:00:02,000\nHej med dig\n\n2\n00:00:03,000 --> 00:00:04,000\nFarvel\n")

    class Counter:
        def __init__(self):
            self.messages = self

        def count_tokens(self, model, messages):
            return SimpleNamespace(input_tokens=5 + len(messages[0]["content"]) // 4)

    lines = []
    assert count_formats(str(da), Counter(), out=lines.append) == 0
    text = "\n".join(lines)
    assert "JSON-liste (i dag)" in text and "linjer nr|tekst" in text and "Indpakningen i dag:" in text


def test_kompakt_answers_as_number_pipe_text(tmp_path, capsys):
    from oversaetter.oversaet import COMPACT_RULE
    from tests.test_oversaet import FakeProvider, request_payload

    def answer(kwargs):
        assert "format" not in kwargs["output_config"]  # intet JSON-skema
        system = kwargs["system"]
        text = system if isinstance(system, str) else "".join(b["text"] for b in system)
        assert COMPACT_RULE in text and "<number>|<Danish text>" in kwargs["messages"][0]["content"]
        return "\n".join(f"{x['i']}|Dansk {x['i']}" for x in request_payload(kwargs)["lines"])

    en, out = write_long(tmp_path, 120), str(tmp_path / "ud.srt")
    fake = FakeProvider("anthropic", answer)
    code = run_translate_test(
        cfg(prompt_cache=True), en, out, "anthropic", "claude-opus-5-5", client=fake, extras=("kompakt",)
    )
    assert code == 0
    report = capsys.readouterr().out
    assert "Faldt tilbage til engelsk: 0" in report and "ekstra kompakt" in report
    assert "Dansk 120" in open(out).read()


def test_kompakt_not_for_deepseek(tmp_path):
    from tests.test_oversaet import FakeProvider

    en = write_long(tmp_path, 10)
    fake = FakeProvider("deepseek", translations)
    code = run_translate_test(cfg(), en, str(tmp_path / "u.srt"), "deepseek", "m", client=fake, extras=("kompakt",))
    assert code == 2 and fake.requests == []


def test_kompakt_restores_position_tags_and_rejects_unknown_codes(tmp_path):
    import pytest

    from oversaetter.oversaet import parse_compact, restore_position, translate_all
    from tests.test_oversaet import FakeProvider, request_payload

    assert restore_position("{\\an5}Hi", "Hej") == "{\\an5}Hej"
    assert restore_position("{\\an5}Hi", "{\\an5}Hej") == "{\\an5}Hej" and restore_position("Hi", "Hej") == "Hej"
    assert parse_compact("1|{\\an5}A\\\\nB")[0]["da"] == "{\\an5}A\nB"
    with pytest.raises(ValueError):
        parse_compact("1|To nye chauffører\\still at")

    def answer(kwargs):  # Opus taber placeringskoden
        return "\n".join(f"{x['i']}|Dansk {x['i']}" for x in request_payload(kwargs)["lines"])

    en = [f"{{\\an5}}Line {i}" if i % 2 else f"Line {i}" for i in range(1, 11)]
    fake = FakeProvider("anthropic", answer)
    res = translate_all(en, "anthropic", fake, "claude-opus-5-5", "low", 50, 60.0, compact=True)
    assert res.da[0] == "{\\an5}Dansk 1" and res.da[1] == "Dansk 2"

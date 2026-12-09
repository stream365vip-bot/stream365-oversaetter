"""8.12.2026 (kombination A efter blindtest runde 8): driften svarer som "nr|tekst" (COMPACT_FORMAT) og laver
ordlisten med Haiku 5.5 high (GLOSSARY_MODEL/GLOSSARY_EFFORT). Begge kan slås fra i .env."""

import logging
import os

import pytest

from oversaetter.config import Config
from oversaetter.oversaet import COMPACT_RULE, parse_compact
from tests.fakes import en_sub
from tests.helpers import srt, system_text
from tests.test_direct import Clock, FakeAnthropic, payload, reply, runner
from tests.test_trin_b6 import arr, ts  # noqa: F401  (fixture)


class CompactClaude(FakeAnthropic):
    """Svarer på oversættelseskald med "nr|tekst" og uden placeringskoden {\\an8}, som Opus gjorde 8.12."""

    def create(self, **kwargs):
        self.requests.append(kwargs)
        if COMPACT_RULE in system_text(kwargs["system"]):
            rows = [f"{x['i']}|Dansk {x['i']}" for x in payload(kwargs)["lines"]]
            return reply("\n".join(rows))
        return self.fix(kwargs)


def movie(arr):  # noqa: F811
    video = arr.add_movie(1, 101, {"days": 2}, [])
    en_path = os.path.splitext(video)[0] + ".en.srt"
    with open(en_path, "w", encoding="utf-8") as f:
        f.write(srt((ts(10), ts(11), "{\\an8}Hello there."), (ts(13), ts(14), "Goodbye now.")))
    arr.movies[1]["subtitles"] = [en_sub(en_path)]
    return video


def test_defaults_are_combination_a():
    c = Config()
    assert c.compact_format is True and c.glossary_model == "claude-haiku-5-5" and c.glossary_effort == "high"


def test_env_can_turn_it_off():
    c = Config.from_env({"COMPACT_FORMAT": "false", "GLOSSARY_MODEL": "", "GLOSSARY_EFFORT": ""})
    assert c.compact_format is False and c.glossary_model == "" and c.glossary_effort == ""


def test_parse_compact_also_reads_json():
    assert parse_compact('{"lines":[{"i":1,"da":"Hej"}]}') == [{"i": 1, "da": "Hej"}]
    assert parse_compact('```json\n{"lines":[{"i":2,"da":"Ja"}]}\n```') == [{"i": 2, "da": "Ja"}]


@pytest.mark.kompakt
def test_production_asks_for_compact_and_restores_position(arr, tmp_path, caplog):  # noqa: F811
    video = movie(arr)
    claude = CompactClaude()
    r, db = runner(arr, tmp_path, claude=claude, clock=Clock())
    with caplog.at_level(logging.INFO, logger="oversaetter"):
        r.run_once()
    assert db.get("movie:1")["status"] == "faerdig"
    first = claude.requests[0]
    assert "format" not in (first.get("output_config") or {})  # intet JSON-skema
    assert "<number>|<Danish text>" in first["messages"][0]["content"]
    with open(os.path.splitext(video)[0] + ".da.srt", encoding="utf-8") as f:
        text = f.read()
    assert "{\\an8}Dansk 1" in text and "Dansk 2" in text


@pytest.mark.kompakt
def test_compact_off_gives_json_as_before(arr, tmp_path):  # noqa: F811
    movie(arr)
    claude = FakeAnthropic()
    r, db = runner(arr, tmp_path, claude=claude, clock=Clock(), compact_format=False)
    r.run_once()
    assert db.get("movie:1")["status"] == "faerdig"
    assert COMPACT_RULE not in system_text(claude.requests[0]["system"])

"""9.12.2026 (V3b i driften): tegnbudget, længere visningstid, deling af lange linjer og øgenavne i ordlisten."""

import os

import pytest

from oversaetter.config import Config
from oversaetter.ordliste import NICKNAME_KEEP
from oversaetter.oversaet import BUDGET_RULE, COMPACT_RULE
from oversaetter.srt import read_file
from tests.fakes import en_sub
from tests.helpers import srt, system_text
from tests.test_direct import Clock, FakeAnthropic, payload, reply, runner
from tests.test_trin_b6 import arr, ts  # noqa: F401  (fixture)

FAST = "Well, you know, I really think that we should go home now."  # 58 tegn på 1 s


class V3bClaude(FakeAnthropic):
    """Svarer "nr|tekst"; replikken med loft får en lang dansk tekst på én linje (over 42 tegn)."""

    def create(self, **kwargs):
        self.requests.append(kwargs)
        if COMPACT_RULE in system_text(kwargs["system"]):
            rows = []
            for x in payload(kwargs)["lines"]:
                text = "Jeg synes virkelig, at vi skal gå hjem nu, ved du." if "max" in x else "Hej."
                rows.append(f"{x['i']}|{text}")
            return reply("\n".join(rows))
        return self.fix(kwargs)


def movie(arr):  # noqa: F811
    video = arr.add_movie(1, 101, {"days": 2}, [])
    en_path = os.path.splitext(video)[0] + ".en.srt"
    with open(en_path, "w", encoding="utf-8") as f:
        f.write(srt((ts(10), ts(11), FAST), (ts(20), ts(22), "Hi.")))
    arr.movies[1]["subtitles"] = [en_sub(en_path)]
    return video


def test_defaults_are_v3b():
    c = Config()
    assert c.reading_budget and c.reading_extend and c.split_long_lines and c.keep_nicknames
    off = Config.from_env(
        {"READING_BUDGET": "false", "READING_EXTEND": "false", "SPLIT_LONG_LINES": "false", "KEEP_NICKNAMES": "false"}
    )
    assert not (off.reading_budget or off.reading_extend or off.split_long_lines or off.keep_nicknames)


@pytest.mark.kompakt
@pytest.mark.laesetid
def test_production_budget_extend_and_split(arr, tmp_path):  # noqa: F811
    video = movie(arr)
    claude = V3bClaude()
    r, db = runner(arr, tmp_path, claude=claude, clock=Clock())
    r.run_once()
    assert db.get("movie:1")["status"] == "faerdig"
    first = claude.requests[0]
    assert BUDGET_RULE in system_text(first["system"])
    lines = payload(first)["lines"]
    assert "max" in lines[0] and "max" not in lines[1]
    cues = read_file(os.path.splitext(video)[0] + ".da.srt")
    long = next(c for c in cues if "gå hjem" in c.text)
    assert "\n" in long.text and all(len(x) <= 42 for x in long.text.split("\n"))  # delt gratis i to
    assert long.end == 12000  # 10-11 s forlænget med 1 s


@pytest.mark.kompakt
@pytest.mark.laesetid
def test_production_everything_off_is_as_before(arr, tmp_path):  # noqa: F811
    video = movie(arr)
    claude = V3bClaude()
    r, db = runner(
        arr, tmp_path, claude=claude, clock=Clock(), reading_budget=False, reading_extend=False, split_long_lines=False
    )
    r.run_once()
    assert BUDGET_RULE not in system_text(claude.requests[0]["system"])
    assert "max" not in payload(claude.requests[0])["lines"][0]
    cues = read_file(os.path.splitext(video)[0] + ".da.srt")
    hej = [c for c in cues if c.text == "Hej."]
    assert [c.end for c in hej] == [11000, 22000]  # ingen forlængelse


def test_glossary_keeps_nicknames_in_production(arr, tmp_path):  # noqa: F811
    movie(arr)
    claude = FakeAnthropic()
    r, _ = runner(arr, tmp_path, claude=claude, clock=Clock(), glossary=True)
    r.run_once()
    systems = [system_text(q["system"]) for q in claude.requests]
    assert any(NICKNAME_KEEP in s for s in systems)

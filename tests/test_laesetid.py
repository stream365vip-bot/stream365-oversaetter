"""9.12.2026: læsetid i testtilstanden - forlængelse ind i pausen og tegnbudget pr. replik."""

import json

from oversaetter import laesetid
from oversaetter.oversaet import BUDGET_RULE, build_system, build_user, run_reading_time
from oversaetter.srt import Cue, read_file
from tests.helpers import srt

FAST = "x" * 34  # 34 tegn på 1 s = 34 tegn/sek.


def test_extend_into_the_pause_but_not_into_the_next_cue():
    cues = [Cue(0, 1000, FAST), Cue(1500, 2500, FAST), Cue(5000, 7000, "Hej.")]
    out, n = laesetid.extend(cues)
    assert n == 2
    assert out[0].end == 1500 - laesetid.GAP_MS  # pausen var kun 0,5 s
    assert out[1].end == 2500 + laesetid.MAX_EXTEND_MS  # højst 1 s, selv om 2 s var nødvendigt
    assert out[2].end == 7000  # langsom replik røres ikke
    assert [c.start for c in out] == [0, 1500, 5000]  # starttider flyttes aldrig
    assert cues[0].end == 1000  # originalen er uændret


def test_extend_only_as_much_as_needed_and_never_over_7_seconds():
    out, _ = laesetid.extend([Cue(0, 1700, "x" * 34), Cue(9000, 9500, "Ja.")])
    assert out[0].end == 2000  # 34 tegn / 17 = 2 s
    out, _ = laesetid.extend([Cue(0, 6800, "x" * 200)])
    assert out[0].end == 7000


def test_budgets_only_for_cues_too_fast_even_with_extension():
    cues = [Cue(0, 1000, FAST), Cue(1100, 2100, FAST), Cue(8000, 10000, "Short line.")]
    assert laesetid.budgets(cues) == [21, None, None]  # nr. 2 kan forlænges 1 s og nå det, nr. 1 kan ikke
    assert laesetid.budgets(cues, with_extend=False) == [21, 21, None]
    assert laesetid.budgets([Cue(0, 500, "x" * 40)], with_extend=False) == [
        24
    ]  # aldrig under 60 % af den engelske længde


def test_chars_ignores_tags_and_counts_line_break_as_space():
    assert laesetid.chars("{\\an8}<i>Hej</i>\nmed dig") == len("Hej med dig")


def test_speed_report():
    s = laesetid.speed([Cue(0, 1000, FAST), Cue(2000, 4000, "Hej."), Cue(5000, 5100, FAST)])
    assert s.over_17 == 0.5 and s.over_20 == 0.5 and s.total_chars == 72


def test_build_user_sends_max_and_system_gets_the_rule():
    payload = build_user(["Well, you know, I think so.", "Yes."], [None, None], 0, 2, [], budgets=[15, None])
    lines = json.loads(payload.split("\n\n", 1)[1])["lines"]
    assert lines == [{"i": 1, "en": "Well, you know, I think so.", "max": 15}, {"i": 2, "en": "Yes."}]
    assert BUDGET_RULE in build_system("v4", "anthropic", extras=("tegnbudget",))
    assert BUDGET_RULE not in build_system("v4", "anthropic")


def test_laesetid_command_writes_a_longer_copy(tmp_path):
    da = tmp_path / "a.da.srt"
    da.write_text(srt(("00:00:01,000", "00:00:02,000", FAST), ("00:00:05,000", "00:00:06,000", "Hej.")), "utf-8")
    printed = []
    assert run_reading_time(str(da), str(tmp_path / "b.da.srt"), printed.append) == 0
    assert read_file(str(tmp_path / "b.da.srt"))[0].end == 3000
    assert "Forlænget: 1 replikker" in printed[0]
    assert run_reading_time(str(da), str(tmp_path / "b.da.srt"), printed.append) == 2  # findes allerede


def test_split_long_single_line_at_comma_and_keeps_position():
    out = laesetid.split_long_lines("{\\an5}Selv hvis jeg sagde ja, ville jeg ikke hjælpe dig med det.")
    assert out == "{\\an5}Selv hvis jeg sagde ja,\nville jeg ikke hjælpe dig med det."


def test_split_rebalances_two_lines_and_italics():
    out = laesetid.split_long_lines("<i>Han vil trække den 27 tons tunge tromle med en</i>\n<i>bulldozer</i>")
    a, b = out.split("\n")
    assert a.startswith("<i>") and b.endswith("</i>") and max(len(a), len(b)) - 7 <= 42
    assert out.replace("<i>", "").replace("</i>", "").replace("\n", " ") == (
        "Han vil trække den 27 tons tunge tromle med en bulldozer"
    )


def test_split_leaves_short_dialog_and_three_lines_alone():
    assert laesetid.split_long_lines("Kort.") == "Kort."
    dialog = "- Jeg ved, alle er oprevne, og det forstår jeg godt, ja.\n- Jep."
    assert laesetid.split_long_lines(dialog) == dialog
    assert laesetid.split_long_lines("a\nb\n" + "x " * 30) == "a\nb\n" + "x " * 30

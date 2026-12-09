"""GLOSSARY_BATCH (6.12.2026): ordliste-kaldet for et afsnit som sin egen Message Batch - ingen rigtige kald."""

from __future__ import annotations

import json
import logging

import pytest

from oversaetter import ordliste
from oversaetter.config import BATCH_FACTOR, Config, model_price
from oversaetter.oversaet import GLOSSARY_BATCH_ID, BatchOutcome, Reply, make_glossary, run_translate_test
from tests.fakes import FakeArr
from tests.helpers import cfg
from tests.test_direct import Clock
from tests.test_direct import runner as direct_runner
from tests.test_forbedringer import GLOSSARY_REPLY, SmartClaude, episode
from tests.test_oversaet import translations
from tests.test_trin_b5 import FakeBatches, FakeClock, write_long
from tests.test_trin_b6 import long_movie

MODEL = "claude-opus-5-5"


@pytest.fixture
def arr(tmp_path):
    return FakeArr(str(tmp_path / "Media"))


class FakeRun:
    """Falsk BatchApi: run() giver svaret (eller et problem) efter `seconds` sekunder."""

    def __init__(self, reply: Reply | None, seconds: float = 90.0):
        self.reply, self.seconds = reply, seconds
        self.requests: list[dict] = []

    def run(self, requests):
        self.requests = list(requests)
        if self.reply is None:
            return BatchOutcome(problems={GLOSSARY_BATCH_ID: "errored i batchen"}, seconds=self.seconds)
        return BatchOutcome(replies={GLOSSARY_BATCH_ID: self.reply}, seconds=self.seconds)


def glossary_reply() -> Reply:
    return Reply(json.dumps(GLOSSARY_REPLY, ensure_ascii=False), 9000, 400, "ok")


def is_glossary(params) -> bool:
    return SmartClaude.system_text(params).startswith(ordliste.PROMPT[:40])


def batch_answer(params) -> str:
    """Svaret i en falsk batch: ordlisten for ordliste-kaldet, ellers oversættelsen af bidden."""
    return json.dumps(GLOSSARY_REPLY, ensure_ascii=False) if is_glossary(params) else translations(params)


# --- make_glossary -------------------------------------------------------------------------------------
def test_glossary_from_the_batch_costs_half_and_makes_no_direct_call():
    claude, usage, api = SmartClaude(), [], FakeRun(glossary_reply())
    wl = make_glossary(
        "anthropic",
        claude,
        MODEL,
        "low",
        ["Big Mike is here."],
        None,
        None,
        60.0,
        lambda *a: usage.append(a),
        batch_api=api,
    )
    assert claude.requests == []  # intet direkte kald
    request = api.requests[0]
    assert request["custom_id"] == GLOSSARY_BATCH_ID
    assert request["params"]["model"] == MODEL and request["params"]["system"] == ordliste.PROMPT
    assert request["params"]["output_config"]["format"]["schema"] == ordliste.SCHEMA
    assert wl.batched is True and wl.waited == 90.0 and len(wl.terms) == 3
    assert wl.cost == pytest.approx(model_price(MODEL, 9000, 400, factor=BATCH_FACTOR))
    assert usage == [(MODEL, 9000, 400, 0, 0, BATCH_FACTOR)]


def test_glossary_is_called_directly_when_the_batch_gives_nothing(caplog):
    claude, usage, api = SmartClaude(), [], FakeRun(None, seconds=1800.0)
    with caplog.at_level(logging.WARNING, logger="oversaetter"):
        wl = make_glossary(
            "anthropic",
            claude,
            MODEL,
            "low",
            ["Big Mike is here."],
            None,
            None,
            60.0,
            lambda *a: usage.append(a),
            batch_api=api,
        )
    assert len(claude.of("ordliste")) == 1
    assert wl.batched is False and wl.waited == 1800.0 and len(wl.terms) == 3
    assert len(usage) == 1 and len(usage[0]) == 5  # fuld pris: ingen faktor
    assert any("batchen gav intet svar (errored i batchen) - kalder direkte" in r.message for r in caplog.records)


def test_no_batch_object_means_a_direct_call_as_before():
    claude = SmartClaude()
    wl = make_glossary("anthropic", claude, MODEL, "low", ["Big Mike is here."], None, None, 60.0)
    assert len(claude.of("ordliste")) == 1 and wl.batched is False and wl.waited == 0.0


# --- driften -------------------------------------------------------------------------------------------
def test_episode_gets_the_glossary_from_a_batch(arr, tmp_path, caplog):
    episode(arr, 5)
    clock, claude = Clock(), SmartClaude()
    r, db = direct_runner(arr, tmp_path, claude=claude, clock=clock, glossary=True, batch_api=True)
    claude.batches = FakeBatches(batch_answer, clock, 60.0, inp=9000, out=400)
    with caplog.at_level(logging.INFO, logger="oversaetter"):
        r.run_once()
    row = db.get("episode:5")
    assert row["status"] == "faerdig"
    assert claude.of("ordliste") == []  # ordlisten kom fra batchen
    assert [x["custom_id"] for x in claude.batches.requests] == [GLOSSARY_BATCH_ID]
    assert json.loads(row["glossary"])["terms"][0]["da"] == "Store Mike"
    assert '"Big Mike" -> "Store Mike"' in claude.of("oversæt")[-1]["system"][0]["text"]
    assert claude.batches.requests[0]["params"]["model"] == "claude-haiku-5-5"  # kombination A, 8.12.2026
    half = model_price("claude-haiku-5-5", 9000, 400, factor=BATCH_FACTOR)
    costs = [c for (c,) in db.conn.execute("SELECT cost_usd FROM spend WHERE item_key = 'episode:5'")]
    assert any(c == pytest.approx(half) for c in costs)
    assert any("Ordliste: kaldet sendes som batch til halv pris" in rec.message for rec in caplog.records)


def test_movie_gets_the_glossary_directly(arr, tmp_path):
    long_movie(arr)
    clock, claude = Clock(), SmartClaude()
    r, db = direct_runner(arr, tmp_path, claude=claude, clock=clock, glossary=True, batch_api=True, films_direct=False)
    claude.batches = FakeBatches(batch_answer, clock, 60.0)
    r.run_once()
    assert db.get("movie:1")["status"] == "faerdig"
    assert len(claude.of("ordliste")) == 1  # film: direkte, så den er hurtigere færdig
    assert [x["custom_id"] for x in claude.batches.requests] == ["2", "3"]


def test_switched_off_the_episode_glossary_is_direct(arr, tmp_path):
    episode(arr, 5)
    clock, claude = Clock(), SmartClaude()
    r, db = direct_runner(
        arr, tmp_path, claude=claude, clock=clock, glossary=True, batch_api=True, glossary_batch=False
    )
    claude.batches = FakeBatches(batch_answer, clock, 60.0)
    r.run_once()
    assert db.get("episode:5")["status"] == "faerdig"
    assert len(claude.of("ordliste")) == 1 and claude.batches.requests == []


def test_without_batch_api_the_episode_glossary_is_direct(arr, tmp_path):
    episode(arr, 5)
    claude = SmartClaude()
    r, db = direct_runner(arr, tmp_path, claude=claude, glossary=True)
    r.run_once()
    assert db.get("episode:5")["status"] == "faerdig" and len(claude.of("ordliste")) == 1


def test_setting_is_on_by_default_and_can_be_switched_off():
    assert Config().glossary_batch is True
    assert Config.from_env({"GLOSSARY_BATCH": "false"}).glossary_batch is False


# --- testtilstanden ------------------------------------------------------------------------------------
def test_report_shows_the_batched_glossary_on_its_own_line(tmp_path, capsys):
    en = write_long(tmp_path, 120)  # 3 bidder: 1 direkte, 2 i batchen
    out = str(tmp_path / "ud.srt")
    clock, claude = FakeClock(), SmartClaude()
    claude.batches = FakeBatches(batch_answer, clock, 60.0, inp=1_000_000, out=100_000)
    code = run_translate_test(
        cfg(), en, out, "anthropic", MODEL, client=claude, clock=clock, sleep=clock.sleep, glossary=True, batch_api=True
    )
    assert code == 0
    report = capsys.readouterr().out
    # ordlisten: (1.000.000*4 + 100.000*20) / 1e6 = 6 -> halv pris 3
    assert "Ordliste: 3 termer, 1 tiltaler, 3.0000 USD (i batch til halv pris, ventetid 1 min 0 s)" in report
    assert "Batch: 2 bidder sendt, 2 lykkedes" in report
    assert "Pris batch (50 %): 6.0000 USD" in report
    # i alt: ordliste 3 + batch 6 + det ene direkte kald
    direct = float(next(x for x in report.splitlines() if x.startswith("Pris direkte:")).split()[2])
    total = float(next(x for x in report.splitlines() if x.startswith("Pris:")).split()[1])
    assert total == pytest.approx(3.0 + 6.0 + direct, abs=1e-4)
    assert len(claude.of("ordliste")) == 0


def test_waiting_for_the_glossary_batch_does_not_use_the_translate_timeout(arr, tmp_path):
    episode(arr, 5)
    clock, claude = Clock(), SmartClaude()
    r, db = direct_runner(
        arr, tmp_path, claude=claude, clock=clock, glossary=True, batch_api=True, translate_timeout_minutes=10
    )
    claude.batches = FakeBatches(batch_answer, clock, 20 * 60.0)  # ordlisten er først klar efter 20 minutter
    r.run_once()
    row = db.get("episode:5")
    assert row["status"] == "faerdig" and claude.of("ordliste") == []


def test_glossary_batch_that_never_finishes_is_canceled_and_called_directly(arr, tmp_path, caplog):
    episode(arr, 5)
    clock, claude = Clock(), SmartClaude()
    r, db = direct_runner(arr, tmp_path, claude=claude, clock=clock, glossary=True, batch_api=True)
    claude.batches = FakeBatches(batch_answer, clock, None)  # bliver aldrig færdig
    with caplog.at_level(logging.WARNING, logger="oversaetter"):
        r.run_once()
    assert db.get("episode:5")["status"] == "faerdig"
    assert claude.batches.canceled is True and len(claude.of("ordliste")) == 1
    assert any("batchen gav intet svar" in rec.message for rec in caplog.records)


def test_blocked_account_in_the_glossary_batch_stops_the_title():
    from oversaetter.konto import AccountBlocked

    class Blocked:
        def run(self, requests):
            raise AccountBlocked("Anthropic melder, at udgiftsgrænsen er nået")

    with pytest.raises(AccountBlocked):
        make_glossary("anthropic", SmartClaude(), MODEL, "low", ["Hi."], None, None, 60.0, batch_api=Blocked())

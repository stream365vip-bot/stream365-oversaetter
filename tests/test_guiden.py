"""Ønsker fra guiden (Fangarr Find og ønsk, 29.11.2026): forrest i køen, ingen batch, og titler uden tekst vises
stadig ikke før tid. Alt med fakes."""

import logging

from oversaetter.db import iso
from tests.test_trin_b6 import direct_firsts, long_movie, setup
from tests.test_trin_c3 import NOW, arr, make, movie, plex, refreshes, rows  # noqa: F401  (fixtures)
from tests.test_trin_c4 import make_api


def test_rush_uses_the_batch_by_default(arr, tmp_path, caplog):  # noqa: F811
    long_movie(arr)
    r, db, claude = setup(arr, tmp_path)
    db.conn.execute("INSERT INTO rush (key, added_at) VALUES ('movie:1', ?)", (iso(),))
    db.conn.commit()
    with caplog.at_level(logging.INFO, logger="oversaetter"):
        r.run_once()
    assert direct_firsts(claude) == [1] and [x["custom_id"] for x in claude.batches.requests] == ["2", "3"]
    assert not any("oversættes direkte uden batch" in rec.message for rec in caplog.records)
    assert db.get("movie:1")["status"] == "faerdig"


def test_rush_skips_the_batch_when_switched_off(arr, tmp_path, caplog):  # noqa: F811
    long_movie(arr)
    r, db, claude = setup(arr, tmp_path, rush_batch=False)
    db.conn.execute("INSERT INTO rush (key, added_at) VALUES ('movie:1', ?)", (iso(),))
    db.conn.commit()
    with caplog.at_level(logging.INFO, logger="oversaetter"):
        r.run_once()
    assert claude.batches.requests == [] and len(direct_firsts(claude)) >= 2  # alt direkte
    assert any("ønsket i guiden - oversættes direkte" in rec.message for rec in caplog.records)
    assert db.get("movie:1")["status"] == "faerdig"


def test_api_rush_adds_to_queue(arr, tmp_path):  # noqa: F811
    arr.add_movie(9, 909, {"days": 1}, [], requested=False)
    a, r, db = make_api(arr, tmp_path)
    code, out = a.handle_post("/api/rush", {"movie_id": 9})
    assert code == 200 and out["rush"] == 1
    assert "movie:9" in db.rush_keys()
    assert db.conn.execute("SELECT source FROM manual WHERE key='movie:9'").fetchone()[0] == "guiden"
    assert a.handle_post("/api/rush", {"nej": 1})[0] == 400


def test_no_text_wish_still_waits(arr, tmp_path, plex):  # noqa: F811
    """Jespers regel: intet på Plex uden danske tekster - heller ikke ønsker fra guiden (Fangarr giver besked)."""
    movie(arr, 1)
    r, db, _ = make(arr, tmp_path)
    r.run_once()
    db.upsert(
        "movie:1",
        media_type="movie",
        media_id=1,
        status="sprunget_over",
        reason="ingen engelsk tekstkilde (søgning efter engelsk fandt intet)",
    )
    db.conn.execute("INSERT INTO rush (key, added_at) VALUES ('movie:1', ?)", (iso(NOW),))
    db.conn.commit()
    assert r.run_once() == 0 and rows(db)["movie:1"]["status"] == "venter" and refreshes(plex) == []


def test_api_wake_wakes_reveal_and_round(arr, tmp_path):  # noqa: F811
    import threading
    from types import SimpleNamespace

    a, r, db = make_api(arr, tmp_path)
    r.wake = threading.Event()
    r.revealer = SimpleNamespace(wake=threading.Event())
    code, out = a.handle_post("/api/wake", {})
    assert code == 200 and out == {"ok": True, "reveal": True}
    assert r.wake.is_set() and r.revealer.wake.is_set()

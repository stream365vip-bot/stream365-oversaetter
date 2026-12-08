"""8.12.2026: film oversættes altid direkte (FILMS_DIRECT), og de første RUSH_DIRECT_EPISODES ønskede afsnit pr.
serie oversættes direkte, så kunden kan begynde at se; resten af ønsket går i batch."""

import logging

from oversaetter.db import Database, iso
from tests.test_trin_b6 import direct_firsts, long_movie, setup
from tests.test_trin_c3 import arr  # noqa: F401  (fixture)


def test_film_goes_directly_by_default(arr, tmp_path, caplog):  # noqa: F811
    long_movie(arr)
    r, db, claude = setup(arr, tmp_path, films_direct=True)
    with caplog.at_level(logging.INFO, logger="oversaetter"):
        r.run_once()
    assert claude.batches.requests == [] and len(direct_firsts(claude)) >= 2
    assert "film oversættes med det samme - oversættes direkte uden batch" in caplog.text
    assert db.get("movie:1")["status"] == "faerdig"


def _db(tmp_path):
    db = Database(str(tmp_path / "o.db"))
    for k in range(1, 6):
        db.upsert(f"episode:{k}", media_type="episode", media_id=k, title=f"A 1x{k}", status="soeger", series_id=10)
    for k in range(6, 8):
        db.upsert(f"episode:{k}", media_type="episode", media_id=k, title=f"B 1x{k}", status="soeger", series_id=20)
    return db


def test_first_three_wished_episodes_per_series(tmp_path):
    db = _db(tmp_path)
    for k in (3, 1, 2, 4, 5, 6, 7):  # rækkefølgen, guiden sendte dem i
        db.conn.execute("INSERT INTO rush (key, added_at) VALUES (?, ?)", (f"episode:{k}", iso()))
    db.conn.commit()
    assert db.rush_first_episodes(3) == {"episode:3", "episode:1", "episode:2", "episode:6", "episode:7"}
    assert db.rush_first_episodes(0) == set()


def test_runner_reason_for_wished_episodes(arr, tmp_path):  # noqa: F811
    r, db, _ = setup(arr, tmp_path, films_direct=True, rush_direct_episodes=1)
    db.upsert("episode:1", media_type="episode", media_id=1, title="A 1x1", status="soeger", series_id=10)
    db.upsert("episode:2", media_type="episode", media_id=2, title="A 1x2", status="soeger", series_id=10)
    for k in (1, 2):
        db.conn.execute("INSERT INTO rush (key, added_at) VALUES (?, ?)", (f"episode:{k}", iso()))
    db.conn.commit()
    assert r._no_batch("episode:1") == "et af de første 1 ønskede afsnit"
    assert r._no_batch("episode:2") is None
    assert r._no_batch("movie:9") == "film oversættes med det samme"
    r.cfg.rush_batch = False
    assert r._no_batch("episode:2") == "ønsket i guiden"

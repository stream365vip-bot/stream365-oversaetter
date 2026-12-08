"""Lille SQLite-database med status for hvert emne og programmets egne udgifter."""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime, timedelta

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    key TEXT PRIMARY KEY,          -- fx "movie:12" eller "episode:345"
    media_type TEXT NOT NULL,
    media_id INTEGER NOT NULL,
    title TEXT,
    status TEXT NOT NULL,          -- soeger, soegt, mangler_engelsk, i_gang, faerdig, forsoeg_igen, fejlet,
                                   -- sprunget_over, ikke_muligt, venter_paa_dansk
    attempts INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    video_path TEXT,
    source TEXT,
    da_path TEXT,
    started_at TEXT,
    updated_at TEXT,
    cost_usd REAL NOT NULL DEFAULT 0,
    flags_before INTEGER,
    flags_after INTEGER,
    fixes INTEGER,
    search_started_at TEXT,        -- Bazarr er bedt om at søge efter dansk (søgningen er ikke vurderet endnu)
    search_jobs TEXT,              -- id'er på Bazarrs søgejob, kommasepareret
    search_at TEXT,                -- tidspunkt for en gyldig søgning (ingen tjeneste på pause før og efter)
    en_search_at TEXT,             -- tidspunkt for seneste gyldige søgning efter engelsk (ingen dansk, ingen kilde)
    series_id INTEGER,             -- sonarrSeriesId (kun afsnit), så ordlisten kan genbruges i serien
    glossary TEXT,                 -- ordlisten (JSON) fra GLOSSARY=on
    en_hi INTEGER,                 -- 1 = oversat fra en engelsk HI/SDH-kilde, 0 = almindelig (NULL = ikke vurderet)
    plex_refresh INTEGER,          -- 1 = Plex bedt om at scanne mappen, 0 = fejlede (NULL = ikke forsøgt)
    bazarr_sync INTEGER,           -- 1 = Bazarr har synkroniseret den danske tekst, 0 = fejlede (NULL = ikke forsøgt)
    batch_id TEXT,                 -- Anthropic Message Batch, der er sendt, men hvis svar ikke er hentet (BATCH_API)
    disk_scan_at TEXT,             -- Bazarr er bedt om "Scan Disk", fordi der ikke var nogen engelsk kilde (trin B8)
    dk_providers TEXT,             -- danske streamingtjenester (JSON-liste) fra TMDB, seneste opslag (trin B9)
    providers_checked_at TEXT,     -- tidspunkt for seneste opslag af tjenesterne (trin B9)
    wait_started_at TEXT           -- titlen begyndte at vente på en officiel dansk tekst (trin B9)
);
CREATE TABLE IF NOT EXISTS spend (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    month TEXT NOT NULL,
    item_key TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cost_usd REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS lookups (
    key TEXT PRIMARY KEY,          -- trin B9, fx "providers:tv:1399", "lang:movie:550", "audio:episode:12"
    value TEXT,                    -- svaret som JSON
    checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS providers (
    name TEXT PRIMARY KEY,         -- Bazarrs navn på tjenesten, fx "opensubtitlescom"
    paused_since TEXT NOT NULL     -- første gang vi så den sat på pause (i træk)
);
CREATE TABLE IF NOT EXISTS reveal (    -- trin C3: nye filer, der først vises i Plex, når de har dansk tekst/tale
    key TEXT NOT NULL,             -- "movie:12" / "episode:345"
    import_at TEXT NOT NULL,       -- tidspunktet for importen i Radarr/Sonarr (en opgradering er en ny række)
    media_type TEXT,
    media_id INTEGER,
    title TEXT,
    path TEXT,                     -- videofilen
    folder TEXT,                   -- mappen, Plex bedes scanne
    status TEXT NOT NULL,          -- venter, vist, erstattet
    reason TEXT,                   -- hvorfor den venter / blev vist
    danish TEXT,                   -- gemt analyse af filen: "lyd", "tekst", "" (intet dansk) eller NULL (ikke set)
    shown_at TEXT,
    shown_by TEXT,                 -- klar, sikkerhedsnet
    PRIMARY KEY (key, import_at)
);
CREATE TABLE IF NOT EXISTS manual (    -- trin C4: valgt med knappen "Oversæt nu" eller "Prøv igen" i Fangarr
    key TEXT PRIMARY KEY,          -- "movie:12" / "episode:345"
    media_type TEXT,
    media_id INTEGER,
    series_id INTEGER,
    title TEXT,
    added_at TEXT NOT NULL,
    source TEXT                    -- "oversaet-nu" eller "proev-igen"
);
CREATE TABLE IF NOT EXISTS rush (      -- ønsket i guiden (Fangarr Find og ønsk): forrest i køen, ingen batch
    key TEXT PRIMARY KEY,          -- "movie:12" / "episode:345"
    added_at TEXT NOT NULL,
    source TEXT
);
"""

# Kolonner tilføjet efter første version. Ældre databaser får dem automatisk, uden at miste rækker.
NEW_COLUMNS = {
    "items": {
        "search_started_at": "TEXT",
        "search_jobs": "TEXT",
        "search_at": "TEXT",
        "en_search_at": "TEXT",
        "series_id": "INTEGER",
        "glossary": "TEXT",
        "en_hi": "INTEGER",
        "plex_refresh": "INTEGER",
        "bazarr_sync": "INTEGER",
        "batch_id": "TEXT",
        "disk_scan_at": "TEXT",
        "dk_providers": "TEXT",
        "providers_checked_at": "TEXT",
        "wait_started_at": "TEXT",
    },
    # Trin C5: kontrol af, at Plex faktisk fik filen efter scanningen.
    "reveal": {
        "plex_state": "TEXT",  # tjekkes, ok, mangler (efter ca. en time), opgivet (efter et døgn), væk (skiftet ud)
        "plex_tries": "INTEGER",  # antal kontroller, hvor filen ikke var i Plex (= antal ekstra scanninger)
        "plex_next": "TEXT",  # næste kontrol
        "plex_ok_at": "TEXT",  # hvornår Plex bekræftede filen
    },
}


def now() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime | None = None) -> str:
    return (dt or now()).isoformat(timespec="seconds")


def month_key(dt: datetime | None = None) -> str:
    return (dt or now()).strftime("%Y-%m")


class Database:
    def __init__(self, path: str):
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        # Parallelle bidder registrerer udgifter fra flere tråde; kaldene serialiseres af oversættelsens lås.
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._upgrade()
        self.conn.commit()

    def _upgrade(self) -> None:
        for table, columns in NEW_COLUMNS.items():
            existing = {row[1] for row in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name not in existing:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")

    # --- ønsker fra guiden (rush) -------------------------------------------------------------------
    RUSH_DAYS = 7

    def rush_keys(self) -> set[str]:
        """Titler ønsket i guiden inden for de seneste RUSH_DAYS dage (forrest i køen)."""
        since = (now() - timedelta(days=self.RUSH_DAYS)).isoformat(timespec="seconds")
        try:
            return {r[0] for r in self.conn.execute("SELECT key FROM rush WHERE added_at >= ?", (since,))}
        except sqlite3.Error:
            return set()

    def rush_first_episodes(self, n: int) -> set[str]:
        """De første n ønskede afsnit pr. serie (i den rækkefølge, guiden sendte dem) inden for RUSH_DAYS dage."""
        if n <= 0:
            return set()
        since = (now() - timedelta(days=self.RUSH_DAYS)).isoformat(timespec="seconds")
        try:
            rows = self.conn.execute(
                "SELECT r.key, i.series_id FROM rush r LEFT JOIN items i ON i.key = r.key "
                "WHERE r.added_at >= ? AND r.key LIKE 'episode:%' ORDER BY r.rowid",
                (since,),
            ).fetchall()
        except sqlite3.Error:
            return set()
        seen: dict[object, int] = {}
        out = set()
        for key, series_id in rows:
            group = series_id if series_id is not None else key
            if seen.get(group, 0) < n:
                seen[group] = seen.get(group, 0) + 1
                out.add(key)
        return out

    def get(self, key: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM items WHERE key = ?", (key,)).fetchone()

    def upsert(self, key: str, **fields) -> None:
        fields["updated_at"] = iso()
        row = self.get(key)
        if row is None:
            cols = ["key", *fields]
            self.conn.execute(
                f"INSERT INTO items ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                (key, *fields.values()),
            )
        else:
            sets = ", ".join(f"{c} = ?" for c in fields)
            self.conn.execute(f"UPDATE items SET {sets} WHERE key = ?", (*fields.values(), key))
        self.conn.commit()

    def find_title(self, title: str) -> list[sqlite3.Row]:
        """Rækker med netop denne titel (uden forskel på store og små bogstaver)."""
        return list(self.conn.execute("SELECT * FROM items WHERE lower(title) = lower(?)", (title.strip(),)))

    def delete(self, key: str) -> None:
        """Slet emnets række (med ordlisten), så næste runde behandler det forfra (`glem`, trin B4f).

        Ventetiden (trin B9) står på rækken og nulstilles dermed; filens lydspor undersøges også forfra.
        """
        self.conn.execute("DELETE FROM items WHERE key = ?", (key,))
        self.conn.execute("DELETE FROM lookups WHERE key = ?", (f"audio:{key}",))
        self.conn.commit()

    def lookup(self, key: str) -> tuple[str | None, datetime | None] | None:
        """Gemt opslag (trin B9): (værdi som JSON, tidspunkt), eller None hvis det ikke er gemt."""
        row = self.conn.execute("SELECT value, checked_at FROM lookups WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        try:
            when = datetime.fromisoformat(row["checked_at"])
        except ValueError:
            when = None
        return row["value"], when

    def save_lookup(self, key: str, value: str | None) -> None:
        self.conn.execute(
            "INSERT INTO lookups (key, value, checked_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, checked_at = excluded.checked_at",
            (key, value, iso()),
        )
        self.conn.commit()

    def with_status(self, status: str) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM items WHERE status = ?", (status,)))

    def series_glossaries(self, series_id: int, exclude_key: str, limit: int = 5) -> list[str]:
        """Ordlister (JSON) fra tidligere afsnit af samme serie, nyeste først."""
        rows = self.conn.execute(
            "SELECT glossary FROM items WHERE series_id = ? AND key != ? AND glossary IS NOT NULL "
            "ORDER BY updated_at DESC LIMIT ?",
            (series_id, exclude_key, limit),
        )
        return [r["glossary"] for r in rows]

    def track_paused(self, paused: list[str], when: datetime | None = None) -> dict[str, datetime]:
        """Husk hvornår hver tjeneste blev sat på pause. Returnerer navn -> siden hvornår (kun dem på pause nu)."""
        when = when or now()
        self.conn.execute(f"DELETE FROM providers WHERE name NOT IN ({', '.join('?' for _ in paused)})", tuple(paused))
        for name in paused:
            self.conn.execute("INSERT OR IGNORE INTO providers (name, paused_since) VALUES (?, ?)", (name, iso(when)))
        self.conn.commit()
        rows = self.conn.execute("SELECT name, paused_since FROM providers").fetchall()
        return {r["name"]: datetime.fromisoformat(r["paused_since"]) for r in rows}

    def add_spend(self, item_key: str | None, input_tokens: int, output_tokens: int, cost: float) -> None:
        self.conn.execute(
            "INSERT INTO spend (ts, month, item_key, input_tokens, output_tokens, cost_usd) VALUES (?, ?, ?, ?, ?, ?)",
            (iso(), month_key(), item_key, input_tokens, output_tokens, cost),
        )
        self.conn.commit()

    def month_spend(self, month: str | None = None) -> float:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) FROM spend WHERE month = ?", (month or month_key(),)
        ).fetchone()
        return float(row[0])

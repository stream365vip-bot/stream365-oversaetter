"""Hovedløkken: find emner, sørg for en gyldig søgning, oversæt (selv eller via Bazarr), og gem status."""

from __future__ import annotations

import glob
import logging
import os
import signal
import subprocess
import time
from datetime import UTC, datetime, timedelta

import httpx2 as httpx

from . import api, feed, kontekst, nyt, status, udgiv
from .clients import GET_TIMEOUT, ApiError, Bazarr, Radarr, Seerr, SeerrIndex, Sonarr, parse_date
from .config import Config
from .credit import apply_credit
from .db import Database, iso
from .direct import (
    CALL_TIMEOUT,
    UPLOADED,
    DbBatchIds,
    DirectTranslator,
    NoEnglish,
    english_cues,
    english_source,
)
from .konto import AccountBlocked
from .plex import refresh_folder
from .postprocess import make_client, postprocess
from .proofread import DbBudget
from .search import PAUSE_WARN, nice_name, paused_providers, search_jobs, unfinished, wait_for_jobs, waiting_text
from .selection import WAITING, Candidate, Selector, Stats, choose_source
from .srt import read_file, write_file_atomic
from .synk import fix_hi_after_upload, sync_after_upload
from .translate import request_translation

log = logging.getLogger("oversaetter")

PROFILE_HINT = "Tjek at dansk er med i sprogprofilen i Bazarr."
# En søgning, der ikke er blevet færdig efter så lang tid (over flere runder), opgives og startes forfra.
STALE_SEARCH = timedelta(hours=2)
LANGUAGES = {"da": "dansk", "en": "engelsk"}
# Emner, der har stået som i_gang så længe, nævnes særskilt i loggen ved opstart.
STUCK_AFTER = timedelta(hours=1)


class Runner:
    def __init__(
        self,
        cfg: Config,
        db: Database,
        http: httpx.Client | None = None,
        claude=None,
        translate=request_translation,
        sleep=time.sleep,
        clock=time.monotonic,
        run_cmd=subprocess.run,
    ):
        self.cfg = cfg
        self.run_cmd = run_cmd  # ffprobe/ffmpeg (kan udskiftes i testene)
        self.db = db
        self.http = http or httpx.Client(timeout=httpx.Timeout(GET_TIMEOUT))
        self.bazarr = Bazarr(cfg, self.http)
        self.radarr = Radarr(cfg, self.http)
        self.sonarr = Sonarr(cfg, self.http)
        self.seerr = Seerr(cfg, self.http)
        self.claude = claude
        self.translate = translate
        self.sleep, self.clock = sleep, clock
        self.stopping = False
        self.searches_left = max(0, cfg.max_searches_per_round)
        self.current: tuple[str, str] | None = None  # (key, titel) på emnet, der behandles lige nu
        # Trin B8: pause efter udgiftsgrænse/nøglefejl hos Anthropic (efter clock) og hvornår den slutter (klokken)
        self.pause_until: float | None = None
        self.pause_kind = ""
        self.pause_at: datetime | None = None
        # Trin B11 (læses af status-jobbet): titler valgt til oversættelse, der ikke er behandlet endnu, og hvornår
        # (time.time) den igangværende titels Message Batch blev sendt (None = venter ikke på en batch).
        self.queue = 0
        self.batch_since: float | None = None
        self.new_warning: str | None = None  # trin C1: seneste advarsel om sprogprofiler (logges kun ved ændring)
        self.last_round: datetime | None = None  # trin C2: hvornår seneste runde startede (vises i Fangarr)
        self.revealer = None  # trin C3: udgivelsen (udgiv.Revealer), når REVEAL=true
        self.wake = None  # trin C2: threading.Event, der vækker løkken før tid (sættes af api.start)

    # --- én runde -----------------------------------------------------------------
    def run_once(self) -> list[Candidate]:
        if self.in_pause(log_line=True):
            return []
        try:
            seerr_index = SeerrIndex(self.seerr.requests())
        except Exception as e:
            log.warning("Kunne ikke hente ønsker fra Seerr: %s - kun mærkede serier behandles i denne runde", e)
            seerr_index = SeerrIndex([])
        self.last_round = datetime.now(UTC)
        new = self.new_imports()
        selector = Selector(
            self.cfg, self.bazarr, self.radarr, self.sonarr, seerr_index, self.db, self.run_cmd, new_imports=new
        )
        try:
            self.sync_new_tags(selector)
        except Exception as e:
            log.warning("Kunne ikke tjekke for nye emner med mærket %s: %s", self.cfg.translate_tag, e)
        try:
            candidates, to_search, stats = selector.find()
        except ApiError as e:
            log.error("Runden er afbrudt: %s", e)
            return []
        self.searches_left = max(0, self.cfg.max_searches_per_round)  # fælles for dansk og engelsk
        candidates += self.search_round(selector, to_search, stats)
        candidates += self.search_round(selector, selector.need_english, stats, language="en")
        self._log_round(stats)
        log.info(
            "Runde: %d mangler dansk, %d oversættes, %d søgt nu, %d venter, %d venter på dansk, "
            "%d fandt dansk ved søgning, %d ikke valgt, %d allerede behandlet, %d sprunget over, %d fejl ved opslag, "
            "%d ukendt i Bazarr",
            stats.wanted,
            len(candidates),
            stats.searched,
            stats.waiting,
            stats.waiting_danish,
            stats.found_danish,
            stats.not_selected,
            stats.done_before,
            len(stats.skipped),
            stats.lookup_errors,
            stats.unknown,
        )
        rush = self.db.rush_keys()
        if rush:  # ønsket i guiden: forrest i køen (sorteringen er stabil, så resten beholder rækkefølgen)
            candidates.sort(key=lambda c: 0 if c.key in rush else 1)
        self.queue = len(candidates)
        for cand in candidates:
            if self.stopping or self.in_pause():
                break
            self.process(cand)
            self.queue = max(0, self.queue - 1)
        return candidates

    # --- trin C1: alt nyt -----------------------------------------------------------------------
    def new_imports(self) -> nyt.NewImports:
        """Importer efter TRANSLATE_ALL_SINCE + sprogprofil i Bazarr til nye titler uden. Fejler aldrig runden."""
        new = nyt.NewImports()
        if self.cfg.translate_all_since:
            try:
                new = nyt.collect(self.cfg, self.sonarr, self.radarr)
            except Exception as e:
                msg = str(e) if isinstance(e, ApiError) else f"{type(e).__name__}: {e}"
                log.warning(
                    "Kunne ikke hente nye importer fra Radarr/Sonarr: %s - kun Seerr og mærket i denne runde", msg
                )
                new = nyt.NewImports()
        imported = len(new)
        try:
            manual = nyt.add_manual(self.db, new)  # trin C4: valgt med en knap i Fangarr
        except Exception as e:
            log.warning("Kunne ikke læse titler valgt i Fangarr: %s: %s", type(e).__name__, e)
            manual = 0
        if not len(new):
            return new
        try:
            series, movies, warning = nyt.ensure_profiles(self.cfg, self.bazarr, new)
        except Exception as e:
            msg = str(e) if isinstance(e, ApiError) else f"{type(e).__name__}: {e}"
            series, movies, warning = 0, 0, f"kunne ikke tjekke sprogprofiler i Bazarr: {msg}"
        if warning != self.new_warning:
            if warning:
                log.warning("Nyt: %s", warning)
            elif self.new_warning:
                log.info("Nyt: sprogprofilerne kan sættes igen")
            self.new_warning = warning
        if series or movies:
            log.info("Nyt: %d serier og %d film fik sprogprofil i Bazarr", series, movies)
        if self.cfg.translate_all_since:
            log.info(
                "Nyt: %d film/afsnit importeret siden %s (seneste %g dage)",
                imported,
                self.cfg.translate_all_since,
                self.cfg.new_lookback_days,
            )
        if manual:
            log.info("Knap: %d film/afsnit valgt i Fangarr venter på oversættelse", manual)
        return new

    # --- pause ved udgiftsgrænse/nøglefejl (trin B8) ------------------------------------------------
    def in_pause(self, log_line: bool = False) -> bool:
        """Holdes der pause? log_line: skriv rundens ene linje om pausen (eller at den er slut)."""
        if self.pause_until is None:
            return False
        if self.clock() < self.pause_until:
            if log_line:
                log.info("Pause pga. %s, prøver igen kl. %s", self.pause_kind, f"{self.pause_at:%H:%M}")
            return True
        if log_line:
            log.info("Pausen pga. %s er slut - prøver at oversætte igen", self.pause_kind)
        self.pause_until = None
        return False

    def _start_pause(self, e: AccountBlocked) -> None:
        minutes = max(0.0, self.cfg.account_pause_minutes)
        self.pause_until = self.clock() + minutes * 60
        self.pause_kind = e.kind
        self.pause_at = datetime.now().astimezone() + timedelta(minutes=minutes)

    # --- nye mærker: bed Bazarr synkronisere -----------------------------------------------
    def sync_new_tags(self, selector: Selector) -> None:
        """Højst én synkronisering med Radarr og én med Sonarr pr. runde, når noget nyt med mærket mangler i Bazarr."""
        tag = self.cfg.translate_tag
        needs: list[tuple[str, str, list[str]]] = []
        radarr_tag = selector.radarr_tag_id()
        if radarr_tag is not None:
            tagged = [
                m for m in selector.all_movies().values() if radarr_tag in (m.get("tags") or []) and m.get("hasFile")
            ]
            if tagged:
                known = {int(m["radarrId"]) for m in self.bazarr.movies_by_ids([int(m["id"]) for m in tagged])}
                new = [m.get("title") or f"film {m['id']}" for m in tagged if int(m["id"]) not in known]
                if new:
                    needs.append(("update_movies", "Radarr", new))
        sonarr_tag = selector.tag_id()
        if sonarr_tag is not None:
            tagged = [
                s
                for s in self.sonarr.all_series()
                if sonarr_tag in (s.get("tags") or []) and (s.get("statistics") or {}).get("episodeFileCount")
            ]
            if tagged:
                bazarr_counts = {
                    int(s["sonarrSeriesId"]): int(s.get("episodeFileCount") or 0)
                    for s in self.bazarr.series_by_ids([int(s["id"]) for s in tagged])
                }
                new = [
                    s.get("title") or f"serie {s['id']}"
                    for s in tagged
                    if int(s["statistics"]["episodeFileCount"]) > bazarr_counts.get(int(s["id"]), -1)
                ]
                if new:
                    needs.append(("update_series", "Sonarr", new))
        for task, name, titles in needs:
            shown = ", ".join(titles[:3]) + (f" og {len(titles) - 3} flere" if len(titles) > 3 else "")
            if self.cfg.dry_run:
                log.info("DRY_RUN: ville bede Bazarr synkronisere med %s nu (nyt med mærket %s: %s)", name, tag, shown)
                continue
            try:
                self.bazarr.sync(task)
                log.info("Beder Bazarr synkronisere med %s (nyt med mærket %s: %s)", name, tag, shown)
            except ApiError as e:
                log.warning("Kunne ikke bede Bazarr synkronisere med %s: %s", name, e)

    # --- gyldige søgninger ------------------------------------------------------------
    def provider_status(self, warn: bool = True):
        """Tjenester på pause lige nu (liste), eller None hvis Bazarrs tjenestestatus ikke kan læses.

        warn: skriv advarslen om tjenester, der har været på pause i over 24 timer (kun ved første tjek i runden).
        """
        try:
            paused = paused_providers(self.bazarr)
        except ApiError as e:
            log.warning("Kunne ikke læse Bazarrs tjenestestatus: %s - der søges ikke i denne runde", e)
            return None
        since = self.db.track_paused([p.name for p in paused])
        now = datetime.now(UTC)
        for p in paused if warn else []:
            if p.name in since and now - since[p.name] > PAUSE_WARN:
                log.warning(
                    "%s har været sat på pause i over %d timer - overvej at slå den fra i Bazarr",
                    nice_name(p.name),
                    PAUSE_WARN.total_seconds() // 3600,
                )
        return paused

    def _wait(self, cand: Candidate, why: str, stats: Stats) -> None:
        stats.waiting += 1
        stats.example(why.split(" til ")[0], cand.title, why)

    def _clear_search(self, cand: Candidate) -> None:
        if self.db.get(cand.key) is not None:
            self.db.upsert(cand.key, search_started_at=None, search_jobs=None)

    def _start_search(self, cand: Candidate, language: str = "da") -> list[int] | None:
        """Bed Bazarr søge. Returnerer id'er på nye søgejob ([] hvis Bazarr søgte med det samme), None ved fejl."""
        before = search_jobs(self.bazarr.jobs())
        try:
            self.bazarr.search(
                cand.media_type,
                cand.media_id,
                series_id=cand.series_id,
                hi=cand.hi and language == "da",
                timeout_s=self.cfg.search_timeout_minutes * 60,
                language=language,
            )
        except ApiError as e:
            log.warning("Kunne ikke bede Bazarr søge efter %s til %s: %s", LANGUAGES[language], cand.title, e)
            return None
        return [i for i in search_jobs(self.bazarr.jobs()) if i not in before]

    def search_round(
        self, selector: Selector, items: list[Candidate], stats: Stats, language: str = "da"
    ) -> list[Candidate]:
        """Sørg for gyldige søgninger. Returnerer de emner, der efter en gyldig søgning skal oversættes.

        language "da": søgning efter dansk (emner uden gyldig søgning). "en": søgning efter engelsk (en gyldig
        søgning fandt ikke dansk, og der er ingen brugbar engelsk kilde). Samme regler om tjenestestatus.
        """
        english = language == "en"
        if english and not items:
            return []
        lang = LANGUAGES[language]
        label = "Engelsk-søgningen" if english else "Søgningen"
        paused = self.provider_status(warn=not english)
        now = datetime.now(UTC)
        finished: list[Candidate] = []
        fresh: list[Candidate] = []
        for cand in items:
            row = self.db.get(cand.key)
            started = parse_date(row["search_started_at"]) if row is not None else None
            if started is None or self.cfg.dry_run:
                fresh.append(cand)
                continue
            jobs = [int(j) for j in (row["search_jobs"] or "").split(",") if j]
            left = unfinished(self.bazarr, jobs) if jobs else []
            if left is None or left:
                if now - started > STALE_SEARCH:
                    log.info("%s for %s blev aldrig færdig - starter en ny", label, cand.title)
                    self._clear_search(cand)
                    fresh.append(cand)
                else:
                    self._wait(cand, "venter på at søgning bliver færdig", stats)
                continue
            finished.append(cand)

        if fresh and paused is None:
            for cand in fresh:
                self._wait(cand, "venter: Bazarrs tjenestestatus kunne ikke læses", stats)
        elif fresh and paused:
            why = waiting_text(paused)
            for cand in fresh:
                self._wait(cand, why, stats)
            log.info(
                "%s - der søges ikke efter %s til %d emner i denne runde", why[0].upper() + why[1:], lang, len(fresh)
            )
        elif fresh:
            started: list[tuple[Candidate, list[int]]] = []
            limit = max(0, self.cfg.max_searches_per_round)
            allowed = self.searches_left
            for cand in fresh[allowed:]:
                self._wait(cand, f"venter: højst {limit} søgninger pr. runde", stats)
            for cand in fresh[:allowed]:
                if self.stopping:
                    break
                why = "ingen dansk og ingen engelsk kilde" if english else f"{cand.reason}, ingen gyldig søgning endnu"
                row = self.db.get(cand.key)
                if not english and row is not None and row["status"] == WAITING:
                    why = f"{cand.reason}, venter på dansk - daglig søgning"
                if self.cfg.dry_run:
                    if not english:
                        stats.example("søger nu", cand.title, f"ville søge nu ({why})")
                    log.info("DRY_RUN: ville søge nu efter %s til %s (%s)", lang, cand.title, why)
                    self.searches_left -= 1
                    continue
                log.info("Søger nu efter %s til %s (%s)", lang, cand.title, why)
                jobs = self._start_search(cand, language)
                if jobs is None:
                    stats.lookup_errors += 1
                    stats.example("fejl", cand.title, "Bazarr kunne ikke starte søgningen")
                    continue
                stats.searched += 1
                self.searches_left -= 1
                if not english:
                    stats.example("søger nu", cand.title, f"søger nu ({cand.reason})")
                self.db.upsert(
                    cand.key,
                    media_type=cand.media_type,
                    media_id=cand.media_id,
                    title=cand.title,
                    **({} if self.db.get(cand.key) else {"status": "soeger"}),
                    search_started_at=iso(),
                    search_jobs=",".join(str(j) for j in jobs),
                    video_path=cand.video_path,
                )
                started.append((cand, jobs))
            all_jobs = [j for _, jobs in started for j in jobs]
            if all_jobs:
                log.info("Venter på at Bazarr bliver færdig med %d søgninger", len(all_jobs))
            left = set(
                wait_for_jobs(self.bazarr, all_jobs, self.cfg.search_timeout_minutes * 60, self.sleep, self.clock)
            )
            for cand, jobs in started:
                if left & set(jobs):
                    self._wait(cand, "venter på at søgning bliver færdig", stats)
                    log.info(
                        "%s for %s er ikke færdig efter %g minutter - ser på den igen i næste runde",
                        label,
                        cand.title,
                        self.cfg.search_timeout_minutes,
                    )
                else:
                    finished.append(cand)

        if not finished:
            return []
        after = self.provider_status(warn=False)
        if after is None or after:
            why = waiting_text(after) if after else "venter: Bazarrs tjenestestatus kunne ikke læses"
            for cand in finished:
                self._clear_search(cand)
                self._wait(cand, why + " (søgningen tæller ikke)", stats)
                log.info("%s for %s tæller ikke: %s - prøver igen senere", label, cand.title, why)
            return []
        ready: list[Candidate] = []
        for cand in finished:
            when = {"en_search_at": iso()} if english else {"search_at": iso()}
            self.db.upsert(cand.key, **when, search_started_at=None, search_jobs=None)
            if self.db.get(cand.key)["status"] == "soeger":
                self.db.upsert(cand.key, status="soegt")
            try:
                item = self.bazarr.item(cand.media_type, cand.media_id)
            except ApiError as e:
                log.warning("Kunne ikke spørge Bazarr om %s efter søgningen: %s", cand.title, e)
                stats.lookup_errors += 1
                continue
            out = selector.after_search(cand, item, stats)
            if out:
                ready.append(out)
        return ready

    def _log_round(self, stats: Stats) -> None:
        """Forklar runden: Bazarrs rå tal, eksempler på valg/fravalg og fejl."""
        if stats.bazarr_movies == 0 and stats.bazarr_episodes == 0:
            log.info("Bazarr melder ingen film eller afsnit, der mangler dansk. %s", PROFILE_HINT)
            return
        log.info(
            "Bazarr melder %d film og %d afsnit på wanted-listen (heraf %d film og %d afsnit uden dansk)",
            stats.bazarr_movies,
            stats.bazarr_episodes,
            stats.wanted_movies,
            stats.wanted_episodes,
        )
        if stats.wanted == 0:
            log.info("Ingen af dem mangler dansk ifølge Bazarr. %s", PROFILE_HINT)
        examples = stats.pick_examples()
        for text in examples:
            log.info("Eksempel: %s", text)
        if len(stats.examples) > len(examples):
            log.info("... og %d flere (se DEBUG-loggen)", len(stats.examples) - len(examples))
            for _, text in stats.examples:
                log.debug("Valg: %s", text)
        for msg, count in stats.errors.items():
            if count > 1:
                log.warning("Samme fejl ramte %d emner: %s", count, msg)

    def process(self, cand: Candidate) -> None:
        if self.cfg.direct:
            self.process_direct(cand)
            return
        if self.cfg.dry_run:
            log.info(
                "DRY_RUN: ville oversætte nu: %s (%s, gyldig søgning fandt ikke dansk) fra %s til %s",
                cand.title,
                cand.reason,
                cand.source_desc,
                cand.da_path,
            )
            return
        self.current = (cand.key, cand.title)
        row = self.db.get(cand.key)
        attempts = (row["attempts"] if row else 0) + 1
        source = cand.source_path or f"subtitles_id:{cand.subtitles_id}"
        self.db.upsert(
            cand.key,
            media_type=cand.media_type,
            media_id=cand.media_id,
            title=cand.title,
            status="i_gang",
            attempts=attempts,
            video_path=cand.video_path,
            source=source,
            da_path=cand.da_path,
            started_at=iso(),
            reason=cand.reason,
        )
        log.info(
            "Gyldig søgning fandt ikke dansk - beder Bazarr oversætte %s (%s, forsøg %d) fra %s",
            cand.title,
            cand.reason,
            attempts,
            cand.source_desc,
        )
        outcome = self.translate(self.bazarr, cand, self.cfg.translate_timeout_minutes)
        if not outcome.ok:
            self._failed(
                cand.key, cand.title, attempts, outcome.reason, outcome.permanent, seconds=self._since(cand.key)
            )
            self.current = None
            return
        log.info("Bazarr har skrevet %s", cand.da_path)
        self.finish(
            cand.key, cand.title, cand.media_type, cand.media_id, cand.video_path, cand.da_path, cand.source_path
        )
        self.current = None

    def process_direct(self, cand: Candidate) -> None:
        """TRANSLATE_MODE=direct: oversæt selv med Claude og aflever filen til Bazarr."""
        cfg = self.cfg
        if cfg.dry_run:
            try:
                en, desc = english_cues(cand, self.run_cmd)
            except NoEnglish as e:
                log.info("DRY_RUN: %s - %s", cand.title, e)
                return
            log.info(
                "DRY_RUN: ville oversætte %d replikker med %s: %s (%s, gyldig søgning fandt ikke dansk) fra %s",
                len(en),
                cfg.translate_model,
                cand.title,
                cand.reason,
                desc,
            )
            return
        if self.claude is None:
            log.warning("%s oversættes ikke: ingen Anthropic-nøgle i %s", cand.title, cfg.anthropic_api_key_file)
            return
        budget = DbBudget(self.db)
        if budget.spent() >= cfg.monthly_budget_usd:
            log.warning(
                "Månedens budget på %.2f USD er nået (brugt %.2f USD) - %s oversættes, når budgettet er der igen",
                cfg.monthly_budget_usd,
                budget.spent(),
                cand.title,
            )
            return
        self.current = (cand.key, cand.title)
        row = self.db.get(cand.key)
        attempts = (row["attempts"] if row else 0) + 1
        # Trin B8: sådan stod titlen før - gendannes, hvis Anthropic afviser kontoen undervejs.
        before = {
            "status": row["status"] if row else "soegt",
            "attempts": row["attempts"] if row else 0,
            "reason": row["reason"] if row else None,
        }
        self.db.upsert(
            cand.key,
            media_type=cand.media_type,
            media_id=cand.media_id,
            title=cand.title,
            status="i_gang",
            attempts=attempts,
            video_path=cand.video_path,
            source=cand.source_path or f"subtitles_id:{cand.subtitles_id}",
            da_path=cand.da_path,
            started_at=iso(),
            reason=cand.reason,
            series_id=cand.series_id,
        )
        try:
            self._translate_direct(cand, cfg, budget, attempts)
        except AccountBlocked as e:
            # Trin B8: intet forsøg brugt, status uændret, intet uploadet - pause, og titlen tages op igen bagefter.
            self.db.upsert(cand.key, **before)
            self._start_pause(e)
            log.error(
                "%s - %s er afbrudt uden upload, og status er uændret (%s). Pause i %g minutter, prøver igen kl. %s",
                e.reason,
                cand.title,
                before["status"],
                cfg.account_pause_minutes,
                f"{self.pause_at:%H:%M}",
            )
        self.current = None
        self.batch_since = None

    def _translate_direct(self, cand: Candidate, cfg: Config, budget: DbBudget, attempts: int) -> None:
        try:
            en, desc, label, by_name = english_source(cand, self.run_cmd)
        except NoEnglish as e:
            self._failed(cand.key, cand.title, attempts, str(e), e.permanent)
            return
        direct = DirectTranslator(
            cfg,
            self.bazarr,
            self.claude,
            budget,
            self.run_cmd,
            self.sleep,
            self.clock,
            context_for=self.context_for,
            glossaries_for=self.glossaries_for,
            batch_ids=DbBatchIds(self.db, on_save=self._batch_saved),
            no_batch=self._no_batch,
        )
        out = direct.translate(cand, en, desc, label, by_name)
        self.db.upsert(cand.key, en_hi=int(out.en_hi))
        if out.glossary is not None:
            self.db.upsert(cand.key, glossary=out.glossary.to_json())
        if not out.ok:
            self.db.upsert(cand.key, cost_usd=out.cost)
            self._failed(cand.key, cand.title, attempts, out.reason, cues=out.lines, seconds=out.seconds)
            return
        self.db.upsert(
            cand.key,
            status="faerdig",
            reason=f"direkte med {out.model}: {out.delivery}",
            cost_usd=out.cost,
            flags_before=out.flags_before,
            flags_after=out.flags_after,
            fixes=out.fixes,
        )
        log.info("Færdig: %s - %s", cand.title, out.summary())
        warnings: list[str] = []
        if out.delivery == UPLOADED:
            # Bazarrs automatiske synk kører heller ikke ved upload: bed om den først, så Plex ser den synkroniserede
            # fil (trin B6b). Fejler den, får Plex besked alligevel.
            synced = sync_after_upload(cfg, self.bazarr, cand, self.sleep, self.clock)
            if synced is not None:
                self.db.upsert(cand.key, bazarr_sync=int(synced))
            # Trin B8: mærker Bazarr alligevel teksten som HI, omdøbes filen, og Bazarr scanner igen (før Plex).
            fix_hi_after_upload(cfg, self.bazarr, cand, self.sleep, self.clock, warnings)
            if self._reveal_pending(cand):
                # Trin C3: filen (eller en anden i mappen) er skjult for kunderne. Udgivelsen beder selv Plex scanne,
                # når hele mappen er klar - væk den, så det sker med det samme.
                self.revealer.wake.set()
            else:
                # Bazarrs egen Plex-opdatering kører kun ved download, ikke ved upload (trin B4g).
                refreshed = refresh_folder(cfg, self.http, cand.video_path)
                if refreshed is not None:
                    self.db.upsert(cand.key, plex_refresh=int(refreshed))
        # Trin B7: til sidst, så en HI-advarsel fra synken kommer med. Fejler aldrig.
        note = "; ".join(warnings) or f"{out.flags_before} flag"
        self._feed(cand.title, cand.media_type, "done", out.lines, out.seconds, out.cost, note)

    def _reveal_pending(self, cand: Candidate) -> bool:
        """Trin C3: skal udgivelsen vise filen (i stedet for at Plex bedes scanne mappen med det samme)?

        Ældre titler (fx med mærket oversaet) og filer, der allerede er vist, får Plex-scanningen som før, så den nye
        danske tekst kommer frem. Fejl her betyder "nej" (så teksten i værste fald vises som før trin C3).
        """
        if not self.cfg.reveal or self.revealer is None:
            return False
        try:
            return udgiv.pending_in(self.db, cand.key, os.path.dirname(cand.video_path))
        except Exception as e:
            log.warning("Udgivelse: kunne ikke slå %s op (%s) - beder Plex scanne som før", cand.title, e)
            return False

    def _no_batch(self, key: str) -> str | None:
        """Hvorfor titlen skal oversættes direkte uden batch - eller None (batch som normalt).

        Film altid (FILMS_DIRECT); ønsker fra guiden alle (RUSH_BATCH=false) eller de første RUSH_DIRECT_EPISODES
        afsnit pr. serie."""
        if self.cfg.films_direct and key.startswith("movie:"):
            return "film oversættes med det samme"
        if not self.cfg.rush_batch:
            return "ønsket i guiden" if key in self.db.rush_keys() else None
        if key.startswith("episode:") and key in self.db.rush_first_episodes(self.cfg.rush_direct_episodes):
            return f"et af de første {self.cfg.rush_direct_episodes} ønskede afsnit"
        return None

    def _batch_saved(self, batch_id: str | None) -> None:
        if batch_id is None:
            self.batch_since = None
        elif self.batch_since is None:
            self.batch_since = time.time()

    def context_for(self, cand: Candidate) -> str | None:
        """CONTEXT=on: filmkonteksten fra Radarr/Sonarr (og TMDB, hvis der er en nøgle). Fejler aldrig."""
        key = self.cfg.tmdb_key()
        tmdb = kontekst.Tmdb(self.cfg.tmdb_url, key, self.http) if key else None
        return kontekst.for_candidate(cand, self.radarr, self.sonarr, tmdb)

    def glossaries_for(self, cand: Candidate) -> list[str]:
        """Ordlister fra tidligere afsnit af samme serie (film: ingen)."""
        if cand.media_type != "episode" or cand.series_id is None:
            return []
        return self.db.series_glossaries(cand.series_id, cand.key)

    def _feed(self, title: str, media_type: str, status: str, cues: int, seconds: float, cost: float, note: str):
        """Trin B7: send titlen til appens backend (FEED_URL). Må aldrig blokere eller fejle oversættelsen."""
        if not self.cfg.feed_url:
            return
        try:
            payload = feed.build_payload(self.cfg, title, media_type, status, cues, seconds, cost, note)
            feed.send(self.cfg, self.http, payload, self.sleep)
        except Exception as e:  # sikkerhedsnet - feed.send fanger selv sine fejl
            log.warning("Feed: kunne ikke sende %s (%s: %s)", title, type(e).__name__, e)

    def _since(self, key: str) -> float:
        """Sekunder siden emnet blev startet (started_at i databasen), 0 hvis ukendt."""
        row = self.db.get(key)
        started = parse_date(row["started_at"]) if row is not None else None
        return max(0.0, (datetime.now(UTC) - started).total_seconds()) if started else 0.0

    def _failed(
        self,
        key: str,
        title: str,
        attempts: int,
        reason: str,
        permanent: bool = False,
        cues: int = 0,
        seconds: float | None = None,
    ) -> None:
        if permanent:
            status = "ikke_muligt"
            log.warning("Springer over: %s - %s", title, reason)
        elif attempts >= 2:
            status = "fejlet"
            log.error("Fejlet: %s - %s. Prøves ikke igen automatisk", title, reason)
        else:
            status = "forsoeg_igen"
            log.warning("Oversættelse mislykkedes for %s - %s. Prøves igen i næste runde", title, reason)
        self.db.upsert(key, status=status, reason=reason)
        if status == "fejlet":
            row = self.db.get(key)
            cost = float(row["cost_usd"] or 0.0) if row is not None else 0.0
            media_type = row["media_type"] if row is not None else key.split(":", 1)[0]
            self._feed(
                title, media_type, "failed", cues, self._since(key) if seconds is None else seconds, cost, reason
            )

    # --- efterbehandling ------------------------------------------------------------
    def _english_path(self, media_type: str, media_id: int, video_path: str, source_path: str | None) -> str | None:
        if source_path and os.path.isfile(source_path):
            return source_path
        # Indlejret kilde: Bazarr har udtrukket sporet til en ekstern fil.
        try:
            item = self.bazarr.item(media_type, media_id) or {}
            path, _, _ = choose_source(item.get("subtitles") or [], prefer_hi=False)
            if path:
                return path
        except Exception:
            pass
        stem = glob.escape(os.path.splitext(video_path)[0])
        found = sorted(p for p in glob.glob(stem + ".en*.srt") if ".forced" not in p.lower())
        return found[0] if found else None

    def finish(self, key, title, media_type, media_id, video_path, da_path, source_path) -> None:
        da = None
        try:
            da = read_file(da_path)
            en_path = self._english_path(media_type, media_id, video_path, source_path)
            en = read_file(en_path) if en_path else []
            if not en:
                log.warning("Fandt ingen engelsk fil til sammenligning for %s - kontrollen bliver begrænset", title)
            result = postprocess(da, en, self.cfg, self.claude, DbBudget(self.db), key, clock=self.clock)
            write_file_atomic(da_path, result.cues)
        except Exception as e:
            log.exception("Efterbehandling af %s fejlede (%s)", title, e)
            self.db.upsert(key, status="faerdig", reason=f"efterbehandling fejlede: {e}")
            self._credit_only(title, da, da_path)
            return
        self.db.upsert(
            key,
            status="faerdig",
            reason=result.proofread,
            cost_usd=result.cost,
            flags_before=result.flags_before,
            flags_after=result.flags_after,
            fixes=result.fixes,
        )
        log.info("Færdig: %s - %s", title, result.summary())
        cues = len(result.cues)
        self._feed(title, media_type, "done", cues, self._since(key), result.cost, f"{result.flags_before} flag")

    def _credit_only(self, title: str, da, da_path: str) -> None:
        """Nødløsning: gem Bazarrs danske tekst med kreditlinjen, når efterbehandlingen fejlede."""
        if not da:
            log.error("Bazarrs danske fil for %s kunne ikke læses - den er ladt urørt", title)
            return
        try:
            cues, credit = apply_credit(da, self.cfg.credit_text)
            write_file_atomic(da_path, cues)
            log.warning("Bazarrs danske tekst for %s er gemt uden korrektur (%s)", title, credit)
        except Exception as e:
            log.error("Kunne heller ikke gemme %s med kreditlinje (%s) - Bazarrs danske fil er ladt urørt", title, e)

    def resume(self) -> None:
        """Emner der stod 'i_gang' da programmet stoppede (ved opstart kører intet andet, så de er alle forladt)."""
        if self.cfg.dry_run:
            return
        rows = self.db.with_status("i_gang")
        now = datetime.now(UTC)
        for row in rows:
            changed = parse_date(row["updated_at"]) or parse_date(row["started_at"])
            age = now - changed if changed else None
            how_long = f"{age.total_seconds() / 3600:.1f} timer" if age else "ukendt tid"
            if age is None or age > STUCK_AFTER:
                log.warning("%s har stået som i_gang i over 1 time (%s) - genoptages nu", row["title"], how_long)
            else:
                log.info("%s stod som i_gang, da programmet stoppede (%s) - genoptages nu", row["title"], how_long)
        for row in rows:
            try:
                self._resume_one(row)
            except Exception as e:
                log.exception("Kunne ikke genoptage %s", row["title"])
                self.db.upsert(row["key"], status="forsoeg_igen", reason=f"uventet fejl ved genoptagelse: {e}")
            self.current = None

    def _resume_one(self, row) -> None:
        self.current = (row["key"], row["title"])
        started = parse_date(row["started_at"])
        da_path = row["da_path"] or ""
        mtime = os.path.getmtime(da_path) if da_path and os.path.exists(da_path) else None
        if self.cfg.direct and mtime and started and mtime > started.timestamp():
            # Filen nåede at blive afleveret (af Bazarr eller os selv) - den er allerede efterbehandlet.
            log.info("%s blev afleveret, før programmet stoppede - markeres som færdig", row["title"])
            self.db.upsert(row["key"], status="faerdig", reason="direkte: afleveret før genstart", batch_id=None)
        elif self.cfg.direct and row["batch_id"]:
            # BATCH_API: programmet stoppede, mens det ventede på batchen. Den er betalt - svarene hentes i første
            # runde i stedet for at sende igen, og genstarten tæller ikke som et forsøg.
            log.info(
                "%s ventede på batch %s, da programmet stoppede - svarene hentes i første runde",
                row["title"],
                row["batch_id"],
            )
            self.db.upsert(
                row["key"],
                status="forsoeg_igen",
                attempts=max(0, (row["attempts"] or 0) - 1),
                reason=f"programmet blev stoppet under ventetiden på batch {row['batch_id']}",
            )
        elif mtime and started and mtime > started.timestamp():
            log.info("Genoptager efterbehandling af %s", row["title"])
            source = row["source"] if row["source"] and not row["source"].startswith("subtitles_id:") else None
            self.finish(
                row["key"], row["title"], row["media_type"], row["media_id"], row["video_path"], da_path, source
            )
        else:
            self._failed(row["key"], row["title"], row["attempts"], "programmet blev stoppet undervejs")

    # --- løkken ---------------------------------------------------------------------
    def loop(self) -> None:
        signal.signal(signal.SIGTERM, self._stop)
        signal.signal(signal.SIGINT, self._stop)
        self.log_start()
        try:
            self.resume()
        except Exception as e:
            self._unexpected(e)
        while not self.stopping:
            try:
                self.run_once()
            except Exception as e:
                self._unexpected(e)
            deadline = time.monotonic() + self.cfg.poll_minutes * 60
            while not self.stopping and time.monotonic() < deadline:
                if self.wake is not None and self.wake.is_set():
                    self.wake.clear()
                    break
                time.sleep(1)
        log.info("Oversætter stoppet")

    def _unexpected(self, e: Exception) -> None:
        """Uventet fejl i løkken: log hele fejlen, markér emnet til nyt forsøg, og fortsæt med næste runde."""
        log.exception("Uventet fejl i hovedløkken: %s: %s - fortsætter med næste runde", type(e).__name__, e)
        self.batch_since = None
        if self.current is None:
            return
        key, title = self.current
        self.current = None
        try:
            self.db.upsert(key, status="forsoeg_igen", reason=f"uventet fejl: {type(e).__name__}: {e}")
            log.warning("%s er markeret som forsoeg_igen og prøves igen i næste runde", title)
        except Exception:
            log.exception("Kunne ikke markere %s som forsoeg_igen", title)

    def log_start(self) -> None:
        log.info(
            "Oversætter startet. DRY_RUN=%s, runde hvert %g minut, budget %.2f USD/måned, TRANSLATE_MODE=%s",
            self.cfg.dry_run,
            self.cfg.poll_minutes,
            self.cfg.monthly_budget_usd,
            self.cfg.translate_mode,
        )
        for key in self.cfg.ignored_keys:
            log.info("%s i .env bruges ikke længere og ignoreres (se README under Indstillinger og beslutninger)", key)
        if self.cfg.direct:
            log.info(
                "Oversætter selv med %s (effort %s), fallback-model %s, højst %d replikker i rettelsesrunden",
                self.cfg.translate_model,
                self.cfg.translate_effort,
                self.cfg.fallback_model,
                self.cfg.max_fix_lines,
            )
            log.info("Kontakter: %s", self.cfg.switches())
            if self.cfg.batch_api:
                log.info(
                    "BATCH_API=true: bid 2 og frem sendes som én Message Batch (halv pris), højst %g min ventetid",
                    self.cfg.batch_timeout_minutes,
                )
            if self.cfg.proofread_keys:
                log.info(
                    "%s i .env bruges ikke i TRANSLATE_MODE=direct og ignoreres", ", ".join(self.cfg.proofread_keys)
                )
        if self.cfg.translate_all_since:
            log.info(
                "TRANSLATE_ALL_SINCE=%s: alt importeret efter datoen oversættes (uden Seerr-ønske eller mærke); "
                "nye titler uden sprogprofil får %s i Bazarr",
                self.cfg.translate_all_since,
                self.cfg.bazarr_profile,
            )
        else:
            log.info("TRANSLATE_ALL_SINCE er tom: kun Seerr-ønsker og mærket %s oversættes", self.cfg.translate_tag)
        if not self.cfg.provider_wait:
            log.info("PROVIDER_WAIT=false: titler på danske streamingtjenester oversættes uden at vente")
        elif not self.cfg.tmdb_key():
            log.info(
                "Ingen TMDB-nøgle i %s - danske streamingtjenester kan ikke slås op, så der oversættes uden at vente",
                self.cfg.tmdb_api_key_file,
            )
        else:
            log.info(
                "Venteregel: titler på en dansk streamingtjeneste venter højst %g dage (film) og %g dage (afsnit) "
                "på en officiel dansk tekst",
                self.cfg.provider_wait_days_movies,
                self.cfg.provider_wait_days_series,
            )
        if self.cfg.feed_url:
            log.info("Feed: færdige og fejlede oversættelser sendes til %s", self.cfg.feed_url)
        else:
            log.info("Feed: FEED_URL er tom - færdige og fejlede oversættelser sendes ikke til appen")
        if self.cfg.dry_run:
            log.info("DRY_RUN er slået til: der søges, synkroniseres og oversættes ikke, og der skrives ingen filer")
        if self.claude is None:
            what = "der oversættes ikke" if self.cfg.direct else "korrektur springes over"
            log.warning("Ingen Anthropic-nøgle fundet i %s - %s", self.cfg.anthropic_api_key_file, what)

    def _stop(self, *_):
        log.info("Stopper efter den igangværende opgave")
        self.stopping = True


def main(cfg: Config) -> None:
    db = Database(os.path.join(cfg.data_dir, "oversaetter.db"))
    client = make_client(cfg, CALL_TIMEOUT / 60 if cfg.direct else None)
    runner = Runner(cfg, db, claude=client)
    status.start(cfg, runner)  # trin B11: egen tråd, påvirker aldrig driften
    udgiv.start(cfg, runner)  # trin C3: nye filer vises først i Plex med dansk tale/tekst (egen tråd)
    api.start(cfg, runner)  # trin C2: intern adresse til Fangarr, egen tråd, påvirker aldrig driften
    runner.loop()

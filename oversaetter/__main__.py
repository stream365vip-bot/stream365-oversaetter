"""Start: `python -m oversaetter` (løkken), `python -m oversaetter test --en .. --da .. --out ..`,
`python -m oversaetter oversaet-test --en .. --out .. --provider .. --model ..`
eller `python -m oversaetter glem "<titel eller tmdb-id>"`."""

from __future__ import annotations

import argparse
import logging
import os
import sys

from .clients import ApiError, Radarr
from .config import Config
from .db import Database
from .oversaet import PROVIDERS, run_translate_test
from .postprocess import make_client, postprocess
from .proofread import DbBudget
from .srt import read_file, write_file_atomic

# Trin B8: glem sletter uden flag kun titler, der ikke bliver oversat af sig selv. Alle andre statusser (faerdig,
# forsoeg_igen, i_gang ...) kræver --alle - en færdig titel ville ellers blive oversat igen for penge ved en fejl.
FORGET_FREELY = ("fejlet", "sprunget_over", "ikke_muligt")


class OneLineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return super().format(record).replace("\r", " ").replace("\n", " | ")


def setup_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(OneLineFormatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.WARNING)
    logging.getLogger("oversaetter").setLevel(level.upper())


class MemoryBudget:
    """Bruges i testtilstand hvis databasen ikke kan åbnes."""

    def __init__(self):
        self.total = 0.0

    def spent(self) -> float:
        return self.total

    def record(self, item_key, input_tokens, output_tokens, cost) -> None:
        self.total += cost


def run_test(cfg: Config, en: str, da: str, out: str, client=None, budget=None) -> int:
    log = logging.getLogger("oversaetter")
    paths = {os.path.abspath(p) for p in (en, da)}
    if os.path.abspath(out) in paths:
        log.error("--out må ikke være den samme fil som --en eller --da")
        return 2
    if os.path.exists(out):
        log.error("%s findes allerede - vælg et nyt filnavn", out)
        return 2
    if budget is None:
        try:
            budget = DbBudget(Database(os.path.join(cfg.data_dir, "oversaetter.db")))
        except Exception:
            budget = MemoryBudget()
    if client is None:
        client = make_client(cfg)
    result = postprocess(read_file(da), read_file(en), cfg, client, budget, item_key="test")
    write_file_atomic(out, result.cues)
    report = (
        "\n".join(
            [
                "Testrapport",
                f"Engelsk kilde: {en}",
                f"Dansk fil: {da}",
                f"Resultat: {out}",
                f"Flag før korrektur: {result.flags_before}",
                f"Flag efter korrektur: {result.flags_after}",
                f"Korrekturmodel: {result.model} (effort {cfg.proofread_effort})",
                f"Rettelser fra korrektur: {result.fixes}",
                f"Kasserede rettelser: {result.rejected}",
                f"Pris: {result.cost:.4f} USD",
                f"Korrektur: {result.proofread}",
                f"Kreditlinje: {result.credit}",
                "Stadig flaget: "
                + (", ".join(f"#{p + 1} {'/'.join(f)}" for p, f in result.remaining.items()) or "ingen"),
            ]
        )
        + "\n"
    )
    with open(out + ".rapport.txt", "w", encoding="utf-8") as f:
        f.write(report)
    print(report, end="")
    return 0


def forget(cfg: Config, what: str, db: Database | None = None, radarr=None, all_statuses: bool = False) -> int:
    """Slet filmens række i items (og dermed dens ordliste), så næste runde behandler den forfra (trin B4f).

    what: titlen, TMDB-id'et (kun tal, slås op i Radarr) eller nøglen ("movie:12"). Rører ikke Bazarr eller filer.
    all_statuses (--alle): må slette en titel med enhver status, også faerdig (trin B8). Uden: kun FORGET_FREELY.
    """
    log = logging.getLogger("oversaetter")
    db = db or Database(os.path.join(cfg.data_dir, "oversaetter.db"))
    what = what.strip()
    rows = []
    if db.get(what) is not None:
        rows = [db.get(what)]
    elif what.isdigit():
        if radarr is None:
            import httpx

            radarr = Radarr(cfg, httpx.Client(timeout=30.0))
        try:
            movies = radarr.by_tmdb(int(what))
        except ApiError as e:
            log.error("Kunne ikke slå TMDB-id %s op i Radarr: %s", what, e)
            return 1
        rows = [r for m in movies if (r := db.get(f"movie:{m.get('id')}")) is not None]
    if not rows:
        rows = db.find_title(what)
    if not rows:
        log.error("Fandt ingen række i items for %r - intet slettet", what)
        return 1
    if len(rows) > 1:
        log.error(
            "%r passer på %d rækker (%s) - brug nøglen, fx glem %s",
            what,
            len(rows),
            ", ".join(r["key"] for r in rows),
            rows[0]["key"],
        )
        return 1
    row = rows[0]
    status = row["status"]
    if status not in FORGET_FREELY and not all_statuses:
        why = (
            "Den ville blive oversat igen (for penge), hvis den danske fil forsvinder"
            if status == "faerdig"
            else "Titlen behandles stadig automatisk"
        )
        log.error(
            "%s (%s) har status %s - glem afvist. %s. Uden --alle sletter glem kun status %s; er det meningen, "
            "så kør igen med --alle",
            row["title"],
            row["key"],
            status,
            why,
            ", ".join(FORGET_FREELY),
        )
        return 1
    db.delete(row["key"])
    log.info(
        "Glemt: %s (%s, status %s, forsøg %d%s) - behandles forfra i næste runde",
        row["title"],
        row["key"],
        row["status"],
        row["attempts"],
        ", med ordliste" if row["glossary"] else "",
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oversaetter")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("run", help="kør løkken (standard)")
    t = sub.add_parser("test", help="kør kun efterbehandlingen på to filer")
    t.add_argument("--en", required=True, help="engelsk .srt")
    t.add_argument("--da", required=True, help="dansk .srt")
    t.add_argument("--out", required=True, help="ny fil der skal skrives")
    o = sub.add_parser("oversaet-test", help="oversæt en hel engelsk fil i bidder (uden Lingarr og korrektur)")
    o.add_argument("--en", required=True, help="engelsk .srt")
    o.add_argument("--out", required=True, help="ny dansk fil der skal skrives")
    o.add_argument("--provider", required=True, choices=PROVIDERS)
    o.add_argument("--model", required=True, help="fx claude-sonnet-5-5, deepseek-v4-pro, gemini-3.8-flash")
    o.add_argument(
        "--effort",
        choices=("none", "minimal", "low", "medium", "high", "xhigh"),
        help="ikke for deepseek; none/minimal = mindst mulig tænkning (kun Gemini, og kun hvis modellen tillader det)",
    )
    o.add_argument("--batch", type=int, default=50, help="replikker pr. bid (standard 50)")
    o.add_argument(
        "--native",
        action="store_true",
        help="kun gemini: Googles egen API i stedet for den OpenAI-kompatible (kræves for effort minimal på Helium)",
    )
    o.add_argument("--prompt", choices=("v3", "v4"), default="v3", help="instruksen (standard v3)")
    o.add_argument("--context", choices=("on", "off"), default="off", help="filmkontekst fra TMDB (kræver --tmdb-id)")
    o.add_argument("--glossary", choices=("on", "off"), default="off", help="ordliste pr. film før bidderne")
    o.add_argument("--tmdb-id", help="TMDB-id til konteksten, fx 12345 (film) eller tv:12345 (serie)")
    o.add_argument("--parallel", type=int, default=1, help="så mange bidder samtidig (standard 1)")
    o.add_argument("--hi", choices=("on", "off"), default="on", help="rens HI/SDH-kilden før bidderne (standard on)")
    o.add_argument("--vis-kontekst", action="store_true", help="skriv filmkonteksten og ordlisten øverst i rapporten")
    o.add_argument(
        "--batch-api",
        action="store_true",
        help="bid 2 og frem som én batch (50 %% rabat): Anthropics Message Batches eller Googles batch (gemini)",
    )
    o.add_argument("--batch-timeout", type=float, default=90, help="minutter før batchen aflyses (standard 90)")
    o.add_argument("--batch-id", help="hent svarene fra en eksisterende batch i stedet for at sende en ny")
    o.add_argument(
        "--ekstra",
        default="",
        help="forsøg, adskilt med komma: think, idiom, examples (Sonnet), nothink (Gemini uden tænk først-linjen), "
        "navne (ordlisten beholder øgenavne, en person kaldes), register (rettelsesrunden må ikke tæmme sproget), "
        "direkte (Opus: 'Answer directly without deliberating.'), cache1h (prompt-cache i 1 time), "
        "alt-batch (også bid 1 i batchen), kompakt (svar som linjer nr|tekst i stedet for JSON), "
        "forlaeng (for hurtige replikker står op til 1 s længere), tegnbudget (loft over tegn på hurtige replikker)",
    )
    o.add_argument("--ordliste-model", help="anden model til ordlisten, fx claude-haiku-5-5 (standard: --model)")
    o.add_argument("--ordliste-effort", choices=("low", "medium", "high"), help="effort til --ordliste-model")
    o.add_argument(
        "--service-tier",
        choices=("flex", "priority"),
        help="kun gemini: Googles takst for kaldene; flex = halv pris mod svingende svartid (mål 1-15 min)",
    )
    o.add_argument(
        "--rettelse", action="store_true", help="kør også driftens rettelsesrunde med samme model (koster et kald)"
    )
    tf = sub.add_parser("tael-format", help="tæl gratis, hvor mange tokens svaret fylder i forskellige formater")
    tf.add_argument("--da", required=True, help="færdig dansk .srt (fx et resultat fra oversaet-test)")
    tf.add_argument("--model", default="claude-opus-5-5")
    lt = sub.add_parser("laesetid", help="læsehastighed i en dansk fil; med --ud en kopi med længere visningstid")
    lt.add_argument("--da", required=True, help="dansk .srt")
    lt.add_argument("--ud", help="skriv en kopi, hvor for hurtige replikker bliver stående op til 1 s længere")
    g = sub.add_parser("glem", help="slet en films række i databasen, så den behandles forfra")
    g.add_argument("what", help='titel, TMDB-id eller nøgle, fx "Idiots", 12345 eller movie:12')
    g.add_argument(
        "--alle", action="store_true", help="slet titlen uanset status, også faerdig (den oversættes så igen)"
    )
    args = parser.parse_args(argv)

    cfg = Config.from_env()
    setup_logging(cfg.log_level)
    if args.cmd == "glem":
        return forget(cfg, args.what, all_statuses=args.alle)
    if args.cmd == "test":
        return run_test(cfg, args.en, args.da, args.out)
    if args.cmd == "tael-format":
        from .oversaet import count_formats

        return count_formats(args.da, make_client(cfg), args.model)
    if args.cmd == "laesetid":
        from .oversaet import run_reading_time

        return run_reading_time(args.da, args.ud)
    if args.cmd == "oversaet-test":
        return run_translate_test(
            cfg,
            args.en,
            args.out,
            args.provider,
            args.model,
            args.effort,
            args.batch,
            prompt=args.prompt,
            context=args.context == "on",
            glossary=args.glossary == "on",
            tmdb_id=args.tmdb_id,
            parallel=args.parallel,
            hi_clean=args.hi == "on",
            show_context=args.vis_kontekst,
            batch_api=args.batch_api,
            batch_timeout=args.batch_timeout,
            batch_id=args.batch_id,
            extras=tuple(x.strip() for x in args.ekstra.split(",") if x.strip()),
            service_tier=args.service_tier,
            native=args.native,
            fix_round=args.rettelse,
            glossary_model=args.ordliste_model,
            glossary_effort=args.ordliste_effort,
        )
    from .runner import main as run_main

    run_main(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())

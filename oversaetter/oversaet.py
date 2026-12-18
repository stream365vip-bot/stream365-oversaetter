"""Testtilstand oversaet-test: oversæt en hel engelsk srt-fil i bidder med sammenhæng - uden Lingarr og korrektur.

Formål (besluttet 18.10.2026): sammenligne modeller i én gennemgang for at se, om Lingarrs linje-for-linje-
oversættelse og Opus-korrekturen kan droppes. Rører ikke driften: ingen database, intet budget, ingen kreditlinje,
og der skrives kun til --out.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace

from . import hi, laesetid, ordliste
from .checks import (
    INFO_FLAGS,
    INTERJECTIONS,
    NOT_NAMES,
    WORD_RE,
    EnglishIndex,
    check_all,
    count_info,
    fix_flags,
    only_filler,
    plain,
)
from .config import BATCH_FACTOR, CACHE_WRITE_FACTOR, FLEX_FACTOR, MODEL_PRICES, Config, model_price, read_key
from .deadline import call_with_timeout
from .konto import AccountBlocked, account_problem
from .srt import Cue, read_file, write_file_atomic

log = logging.getLogger("oversaetter")

PROVIDERS = ("anthropic", "deepseek", "gemini")
BASE_URLS = {
    "deepseek": "https://api.deepseek.com",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
}
PROVIDER_NAMES = {"anthropic": "Anthropic", "deepseek": "DeepSeek", "gemini": "Gemini"}
GLOSSARY_BATCH_TIMEOUT_MINUTES = 30  # så længe ventes der på ordlistens batch, før den aflyses og kaldes direkte
GLOSSARY_BATCH_POLL = 15  # sekunder mellem opslag på ordlistens batch
GLOSSARY_BATCH_ID = "ordliste"
CONTEXT_BEFORE = 5
CONTEXT_AFTER = 3
GLOSSARY_SIZE = 30
MAX_TOKENS = 16000
TEMPERATURE = 0.3

# Lingarr-prompt v3, regel 1-15. Regel 8 og 15 er tilpasset til bidder.
SYSTEM_PROMPT = """You are an experienced Danish subtitler translating from English to Danish for Danish viewers. \
You receive a batch of numbered English subtitle cues as JSON in "lines". Translate each number on its own and \
keep its number "i".
1. Write natural spoken Danish, the way Danes actually talk. Translate the meaning, not word by word.
2. Use only Danish words and Danish spelling with æ, ø and å. Never use Norwegian, Swedish or German words or letters.
3. Translate every English word except names. These short words may stay: okay, hey, wow, yo, cool, nice, shit, \
fuck, bro.
4. Watch out for English spelling sneaking in: "her" (not "here"), "så" (not "so"), "lige" (not "llige"), \
"vel" (not "well").
5. Keep it short: at most 2 lines and at most 40 characters per line. Leave out filler words if needed, never \
information that matters.
6. Line breaks: if the source has two lines, use two lines. Split long sentences at a natural place.
7. Two speakers: keep "-" at the start of both Danish lines when the source has them. Never add "-" otherwise.
8. Half sentences: a cue is often part of a sentence that continues in the next cue. Translate only the words in \
that cue and keep them under its own number, but make the sentence read correctly across cues (e.g. "ikke tid / \
til at vente"). Never move words to another number, and never merge or split numbers.
9. Numbers keep their value. Digits stay digits. Numbers written as words become Danish words.
10. Names of people, places, companies, groups, shows and brands stay unchanged.
11. Keep negations correct. "Do not disrespect my science" means "Vis lidt respekt for min videnskab".
12. Swearing and insults: same strength as the source. Plural stays plural.
13. Slang: translate what the character means. "Sue me." -> "Så sagsøg mig." "That's it, JD." (angry) -> \
"Nu er det nok, JD." "Let's go." -> "Kom så." "Fancy." -> "Fint." "Executive decision." -> "Det bestemmer jeg." \
"frequent-flyer miles" -> "bonuspoint" "smelling bacon" (police) -> "lugter strisser" "My man!" -> "Sådan, mand!" \
"I like her ink" -> "Jeg kan lide hendes tatoveringer" "Bet." -> "Aftale." "ferocious rats" -> "glubske rotter" \
"beast" -> "uhyre" (never "bestie") "either way" -> "uanset hvad"
14. Be consistent: use the same Danish word for a name or recurring term every time. "glossary" shows how names \
and recurring terms were translated earlier in this file: follow it.
15. "context_before" (the previous cues, with their finished Danish translation when there is one) and \
"context_after" (the next cues) are only for understanding. Never translate, repeat or return them. \
Reply with JSON only, no notes.

Format: keep formatting tags such as <i>...</i>. Keep the line breaks of the source and write a line break as \
\\n (at most 2 lines, at most 40 characters per line). Reply ONLY with JSON of the form \
{"lines":[{"i":<number>,"da":"<Danish text>"}]} with exactly one entry for every number in "lines" and no others."""

# Prompt v4 (18.10.2026): v3 med prioritering, færre regler og ét forkert/rigtigt eksempel pr. regel.
SYSTEM_PROMPT_V4 = """You are an experienced Danish subtitler translating from English to Danish for Danish viewers. \
You receive a batch of numbered English subtitle cues as JSON in "lines". Translate each number on its own and \
keep its number "i".
When rules conflict, this order wins: 1) the meaning is right, 2) at most 2 lines and at most 40 characters per \
line, 3) natural spoken Danish, 4) style and tone.
1. Meaning, not words: write Danish the way Danes actually talk. Wrong: "Det er ikke min kop te." Right: "Det er \
ikke lige mig."
2. Only Danish words and spelling with æ, ø and å, never Norwegian, Swedish or German. Translate every English word \
except names; only these may stay: okay, hey, wow, yo, cool, nice, shit, fuck, bro. Wrong: "Uansett hva, please." \
Right: "Uanset hvad, kom nu."
3. Anglicisms: translate what is meant. "I mean" -> "altså", "like" (filler) -> leave out or "ligesom", "you know" \
-> "du ved" or leave out, "whatever" -> "og hvad så"/"lige meget", "deal with it" -> "lev med det", "I'm good" -> \
"ellers tak"/"jeg klarer mig", "no way" -> "glem det"/"det kan ikke passe", "at the end of the day" -> "når alt \
kommer til alt", "reach out" -> "kontakte", "off the record" -> "mellem os", "check" (confirming) -> "tjek", \
"yikes" -> "uha", "please" (begging) -> "kom nu"/"vær sød". Wrong: "Jeg mener, det er fint." Right: "Altså, det er \
fint."
4. Generic "you" (anyone) becomes "man". "You" said to a person stays "du"/"I". Wrong: "You never know." -> "Du ved \
aldrig." Right: "Man ved aldrig."
5. Compound nouns are one word. Wrong: "bil nøgle", "nattesyns briller". Right: "bilnøgle", "hovednøgle", \
"nattesynsbriller".
6. Lower case for weekdays, months, nationalities and languages. Wrong: "på Mandag i Juni", "Han er Svensk." Right: \
"på mandag i juni", "Han er svensk."
7. Filler sounds (uh, um, hm, hmm, ah, ugh) are left out. A cue with only filler sounds gets an empty "da": "". \
"Yeah." / "Okay." / "Right." / "Sure." alone -> "Ja." / "Okay." / "Nemlig." / "Klart." Wrong: "Øh, jeg ved det \
ikke." Right: "Jeg ved det ikke."
8. Short: at most 2 lines and at most 40 characters per line. Leave out filler, never information that matters. If \
the source has two lines, use two lines, and split long sentences at a natural place. Wrong: "Jeg har overhovedet \
ikke tænkt mig at tage med dig derhen i aften." Right: "Jeg tager ikke med\\ndig derhen i aften."
9. Half sentences: a cue is often part of a sentence that continues in the next cue. Translate only the words in \
that cue under its own number, but make the sentence read correctly across cues. Never move words to another \
number, and never merge or split numbers. Wrong: 12 "Jeg har ikke tid til at vente", 13 "". Right: 12 "Jeg har \
ikke tid", 13 "til at vente."
10. Keep <i>...</i> and speaker dashes: "-" at the start of both lines when the source has them. Wrong: "<i>Hvor \
er du?" Right: "<i>Hvor er du?</i>"
11. Numbers keep their value. Digits stay digits, numbers written as words become Danish words. Wrong: "three \
days" -> "3 dage". Right: "tre dage". Convert measurements to metric units, as Danish subtitles do: miles -> \
kilometer, feet -> meter, pounds -> kilo, Fahrenheit -> Celsius. Round naturally ("five miles" -> "otte kilometer").
12. Names of people, places, companies, groups, shows and brands stay unchanged. Song lyrics and signs are \
translated unless they are names. Wrong: "John" -> "Jens". Right: "John".
13. Other foreign languages in the source (French, Spanish ...) stay exactly as written. Wrong: "Merci." -> "Tak." \
Right: "Merci."
14. Negations stay correct. Wrong: "Do not disrespect my science" -> "Respektér ikke min videnskab." Right: "Vis \
lidt respekt for min videnskab." A yes-answer to a negative question keeps its meaning: "Diane har vel ikke noget \
imod det?" - "Definitely." Wrong: "Bestemt ikke." Right: "Nej, slet ikke." or "Helt sikkert."
15. Swearing, insults and slang: same strength as the source, plural stays plural, and translate what the \
character means. "Sue me." -> "Så sagsøg mig." "Let's go." -> "Kom så." "Executive decision." -> "Det bestemmer \
jeg." "Bet." -> "Aftale." "beast" -> "uhyre" (never "bestie"). Wrong: "Fancy." -> "Fancy." Right: "Fint."
Ordspil og bogstavlege: kan ordspillet ikke laves naturligt på dansk, så oversæt meningen ligeud (fx 'sundhed og THC \
hænger sammen'). Opfind aldrig halvengelske eller sammensatte volapyk-ord, og behold aldrig det engelske ord for at \
redde ordspillet.
Fixed translations (never leave these in English): "bitch" -> "kælling", "bitches" -> "kællinger", "dude" -> \
"mand"/"makker", "nobody"/"nobodies" (a loser) -> "et nul"/"nuller", "crew" -> "bande"/"hold", "bossman" -> \
"chefen", "Mr."/"Mrs." -> "hr."/"fru", "guys" -> "folkens"/"venner", "keep shooting" (with a gun) -> "bliv ved med \
at skyde", "frequent-flyer miles" -> "bonuspoint", "Who gives a shit?" -> "Hvem fanden går op i det?", "Bye for \
now" -> "Farvel så længe", "checkpoint"/"checkpoints" -> "kontrolpost"/"kontrolposter", "lifer" -> \
"karrieresoldat", "Copy." (on the radio) -> "Modtaget." (every time, never "Forstået" in between), "Flight deck \
to cockpit" -> "Flydæk til cockpit". "alle sammen" is always two words. Translate "Oh my God" consistently as \
"Åh gud" (not "Herregud" in between) and "Jesus." (an exclamation) as "Jøsses." or "Åh gud.", unless the film \
glossary says otherwise. "Shit." or "Oh, shit." as a cue on its own -> "Pis." / "Åh, pis."
16. Consistency: use the same Danish word for a name or recurring term every time. Follow the film glossary (if \
given) exactly and use its "address" (du/De) between the same characters through the whole film. "glossary" in the \
request shows how names and recurring terms were translated earlier in this file: follow it. Wrong: "Store Mike" \
in one cue and "Big Mike" in the next. Right: the same every time.
17. "context_before" (the previous cues, with their finished Danish translation when there is one) and \
"context_after" (the next cues) are only for understanding. Never translate, repeat or return them. \
Reply with JSON only, no notes.
Et navn i [klammer] foran en linje fortæller, hvem der taler. Brug det til du/I, han/hun og tiltale. Skriv aldrig \
navnet eller klammerne i den danske tekst.
Når den engelske replik har streger ("- "), skal alle danske linjer i replikken starte med "- ".
Når en replik har to linjer, der tydeligt siges af to forskellige personer (spørgsmål og svar, ordre og \
kvittering, to forskellige navne i talernoterne), så sæt '- ' foran begge danske linjer, også selv om den engelske \
ikke har streger. Er du i tvivl, så lad være.

Format: write a line break as \\n. Reply ONLY with JSON of the form {"lines":[{"i":<number>,"da":"<Danish text>"}]} \
with exactly one entry for every number in "lines" and no others."""

# Kun for deepseek/gemini i v4: de tænker bedst, når de bliver bedt om det.
THINK_FIRST = (
    "First make a rough translation in your own thoughts, review it for anglicisms and for lines that are too long, "
    "and output only the finished JSON."
)


# Forsøg med Sonnet (5.12.2026, kun oversaet-test --ekstra). Driften sender ingen af dem.
EXTRAS = (
    "think",
    "idiom",
    "examples",
    "nothink",
    "navne",
    "register",
    "direkte",
    "cache1h",
    "alt-batch",
    "kompakt",
    "forlaeng",
    "tegnbudget",
)
# 9.12.2026 (læsetid, kun oversaet-test --ekstra tegnbudget); skærpet kl. 09:27 efter blindtest runde 9:
# intet indholdstab, hellere over loftet.
BUDGET_RULE = (
    'Some cues in "lines" have "max": the most characters (spaces included, a line break counts as one) the Danish '
    "text should have, so the viewer can read it in time. Get close to max by condensing like a professional "
    "subtitler: drop filler words, hesitations, repetitions and redundant phrasing, and use shorter Danish words. "
    "Never drop or change names, nicknames, titles, places, numbers, objects or the word that carries the point of "
    "the line, and never change what happens or who does what. If max cannot be reached without losing any of "
    "that, go over max - meaning always comes before length. The Danish must stay grammatical and natural. Cues "
    'without "max" are translated as usual.'
)
# Anthropics råd til Sonnet 5.5 ved JSON-svar: linjen skal stå allersidst i systeminstruksen.
THINK_LINE = "Think the problem through before you answer."
IDIOM_RULE = """Idiomatic Danish - critical rule
Translate meaning, not English wording or sentence structure. First understand what the speaker actually means in \
this scene. Then write the line the way a native Danish speaker would naturally say that same thing.
Treat idioms, phrasal verbs, metaphors and conversational expressions as complete units of meaning, never as \
individual words. Prefer an established Danish expression, even when its words are completely different from the \
English ones. Never keep an English expression just because a Danish word-for-word version exists.
For every cue, ask: "What would a Dane say in exactly this situation?" If you can hear the English sentence behind \
the Danish line, rewrite it.
Before you finish, compare each Danish line with the source: negations, reservations, who does what to whom, facts, \
tone and strength must all be preserved. Shorten by rewriting, never by dropping meaning."""
# Eksemplerne er med vilje ikke taget fra testafsnittene, så testen ikke måler udenadslære.
IDIOM_EXAMPLES = """<examples>
These show the principle. They are not fixed translations.
"It's your call." Literal: "Det er dit kald." Natural: "Det bestemmer du."
"That makes two of us." Literal: "Det gør to af os." Natural: "Det er vi to om."
"She caught him red-handed." Literal: "Hun fangede ham rødhændet." Natural: "Hun tog ham på fersk gerning."
"Let's call it a day." Literal: "Lad os kalde det en dag." Natural: "Lad os stoppe for i dag."
"You have no idea what you're dealing with." Literal: "Du har ingen idé om, hvad du har med at gøre." Natural: \
"Du aner ikke, hvad du er oppe imod."
"I'm not buying it." Literal: "Jeg køber det ikke." Natural: "Den hopper jeg ikke på."
</examples>"""


DIRECT_LINE = "Answer directly without deliberating."


def build_system(
    version: str, provider: str, context: str | None = None, glossary=None, extras: tuple[str, ...] = ()
) -> str:
    """Systeminstruksen: v3 eller v4, evt. med filmkontekst og ordliste (samme for alle bidder, så den caches).

    extras (kun oversaet-test --ekstra): "idiom" = reglen mod ordret oversættelse, "examples" = kontrasteksempler,
    "think" = Anthropics tænk-linje som allersidste linje, "nothink" = uden THINK_FIRST til Gemini/DeepSeek.
    "navne" (ordlisten: øgenavne, en person kaldes, beholdes) og "register" (rettelsesrunden må ikke tæmme sproget)
    ændrer ikke denne instruks.
    """
    parts = [SYSTEM_PROMPT_V4 if version == "v4" else SYSTEM_PROMPT]
    if version == "v4" and provider in ("deepseek", "gemini") and "nothink" not in extras:
        parts[0] += "\n" + THINK_FIRST
    if "idiom" in extras:
        parts.append(IDIOM_RULE)
    if "examples" in extras:
        parts.append(IDIOM_EXAMPLES)
    if context:
        parts.append(context)
    block = glossary.block() if glossary is not None else ""
    if block:
        parts.append(block)
    if "think" in extras:
        parts.append(THINK_LINE)
    if "direkte" in extras:  # 8.12.2026: Anthropics forslag til mindre tænkning end effort low
        parts.append(DIRECT_LINE)
    if "tegnbudget" in extras:  # 9.12.2026: loft over antal tegn på de hurtige replikker
        parts.append(BUDGET_RULE)
    return "\n\n".join(parts)


OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"i": {"type": "integer"}, "da": {"type": "string"}},
                "required": ["i", "da"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["lines"],
    "additionalProperties": False,
}


class KeyMissing(Exception):
    """Nøglen til en provider mangler. Teksten er dansk og vises direkte."""


@dataclass
class Reply:
    text: str
    input_tokens: int  # almindelige tokens ind (uden prompt-cachens)
    output_tokens: int
    stop: str  # "ok", "refusal", "max_tokens", "content_filter" ...
    cache_read: int = 0  # tokens læst fra prompt-cachen (10 % af inputprisen)
    cache_write: int = 0  # tokens skrevet til prompt-cachen (125 % af inputprisen)
    thinking: bool = False  # svaret havde en tænkeblok (tænkningen er skjult, men tæller som tokens ud)
    think_tokens: int = 0  # tænke-tokens, når udbyderen oplyser dem (også Anthropic fra 8.12.2026); talt med i output


@dataclass
class TranslateResult:
    da: list[str]
    fallback: list[int] = field(default_factory=list)  # positioner (0-baseret) der beholdt den engelske tekst
    batches: int = 0
    calls: int = 0
    input_tokens: int = 0  # uden prompt-cachens tokens
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    usage: dict[str, list[int]] = field(default_factory=dict)  # model -> [ind, ud, cache-læs, cache-skriv]
    by_fallback: int = 0  # replikker oversat af fallback-modellen efter refusal
    timed_out: bool = False  # tidsgrænsen (deadline) blev nået, før alle bidder var oversat
    thinking_calls: int = 0  # direkte kald, hvor svaret havde en tænkeblok
    think_tokens: int = 0  # tænke-tokens i alt (kun udbydere, der oplyser dem)
    batch: BatchStats | None = None  # kun med batch_api (oversaet-test --batch-api, driften BATCH_API=true)


@dataclass
class BatchStats:
    """Bidder sendt som én Anthropic Message Batch. Tokens tælles for sig (de koster BATCH_FACTOR)."""

    sent: int = 0
    ok: int = 0  # bidder, hvis svar fra batchen bestod kontrollen
    direct_after: int = 0  # bidder, der blev oversat direkte bagefter (fejl, manglede, ugyldige eller timeout)
    seconds: float = 0.0  # ventetid fra batchen blev sendt, til svarene var hentet
    canceled: bool = False  # --batch-timeout udløb, og batchen blev aflyst
    reused: bool = False  # --batch-id/gemt batch: svarene er hentet fra en eksisterende batch (intet sendt)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    think_tokens: int = 0  # 8.12.2026: tænke-tokens i batchens svar (tæller med i output_tokens)


class BatchGone(Exception):
    """Anthropic kender ikke batchen (HTTP 404): den er slettet, eller id'et er forkert."""


def _batch_status(batch) -> str:
    counts = getattr(batch, "request_counts", None)
    return (
        f"status {getattr(batch, 'processing_status', '?')} (i gang {_int(counts, 'processing')}, "
        f"lykkedes {_int(counts, 'succeeded')}, fejlet {_int(counts, 'errored')}, aflyst {_int(counts, 'canceled')}, "
        f"udløbet {_int(counts, 'expired')})"
    )


@dataclass
class BatchOutcome:
    replies: dict[str, Reply] = field(default_factory=dict)  # custom_id -> svar (kun result.type "succeeded")
    problems: dict[str, str] = field(default_factory=dict)  # custom_id -> hvorfor der intet svar er
    seconds: float = 0.0
    canceled: bool = False


class BatchApi:
    """Send bidder som én Anthropic Message Batch og vent på svarene (oversaet-test og driften med BATCH_API=true).

    Spørger hvert `poll` sekund, om batchen er færdig ("ended"), og logger hvert svar på INFO med status og tællere.
    Hvert opslag har en hård tidsgrænse (`call_timeout`) og ingen SDK-genforsøg, så en hængende forbindelse aldrig
    får løkken til at stå stille. Hvert `log_every` sekund logges den samlede ventetid. Udløber `timeout_minutes`,
    aflyses batchen (batches.cancel); de svar, der nåede at blive færdige, bruges stadig.
    batch_id (--batch-id): send intet, men hent svarene fra en eksisterende batch.

    Driften (BATCH_API=true, trin B6) bruger desuden:
    on_id(batch_id | None): kaldes med batchens id, så snart den er sendt (gemmes i databasen), og med None, når en
        gemt batch ikke kan bruges.
    quiet: hvert opslag logges på DEBUG; hvert `log_every` sekund en INFO-linje med status og tællere.
    resend: kan den gemte batch ikke bruges (ukendt, udløbet, aflyst - intet svar lykkedes), sendes en ny.
    """

    def __init__(
        self,
        client,
        timeout_minutes: float = 90,
        sleep=time.sleep,
        clock=time.monotonic,
        poll: float = 30,
        log_every: float = 300,
        cancel_wait: float = 120,
        batch_id: str | None = None,
        call_timeout: float = 60,
        results_timeout: float = 600,
        on_id=None,
        quiet: bool = False,
        resend: bool = False,
    ):
        self.client, self.timeout = client, max(0.0, timeout_minutes * 60)
        self.sleep, self.clock = sleep, clock
        self.poll, self.log_every, self.cancel_wait = poll, log_every, cancel_wait
        self.batch_id = batch_id
        self.call_timeout, self.results_timeout = call_timeout, results_timeout
        self.on_id, self.quiet, self.resend = on_id, quiet, resend
        self.last = None  # seneste svar fra batches.retrieve (til ventelinjen)
        # Opslag (retrieve/cancel): kort SDK-timeout og ingen genforsøg - løkken prøver selv igen om `poll` sekunder.
        with_options = getattr(client, "with_options", None)
        self.poll_client = with_options(timeout=call_timeout, max_retries=0) if callable(with_options) else client

    def _call(self, name: str, *args, timeout: float | None = None):
        fn = getattr(self.poll_client.messages.batches, name)
        return call_with_timeout(fn, timeout or self.call_timeout, *args)

    def _ask(self, batch_id: str):
        """Ét opslag (batches.retrieve). Logger status og tællere (INFO, quiet: DEBUG). None, hvis opslaget fejlede.

        Rejser BatchGone, hvis Anthropic ikke kender batchen (HTTP 404).
        """
        try:
            batch = self._call("retrieve", batch_id)
        except Exception as e:  # timeout, netværk, API-fejl: løkken prøver igen
            blocked = account_problem(e)
            if blocked is not None:  # trin B8: batchens id bliver stående, så svarene hentes efter pausen
                raise blocked from e
            if getattr(e, "status_code", None) == 404:
                raise BatchGone(f"batchen findes ikke ({type(e).__name__})") from None
            log.warning(
                "Kunne ikke spørge til batch %s (%s: %s) - prøver igen om %g sekunder",
                batch_id,
                type(e).__name__,
                str(e)[:200],
                self.poll,
            )
            return None
        self.last = batch
        log.log(logging.DEBUG if self.quiet else logging.INFO, "Batch %s: %s", batch_id, _batch_status(batch))
        return batch

    def _notify(self, batch_id: str | None) -> None:
        if self.on_id is not None:
            self.on_id(batch_id)

    def run(self, requests: list[dict]) -> BatchOutcome:
        if not requests:
            return BatchOutcome()
        started = self.clock()
        if self.batch_id:
            batch_id = self.batch_id
            if self.resend:
                log.info("Henter svarene fra den gemte batch %s - intet sendes igen", batch_id)
            else:
                log.info("Henter svarene fra den eksisterende batch %s (--batch-id) - intet sendes", batch_id)
            outcome = self._wait(batch_id, "", requests, first=True)
            if not self.resend or outcome.replies or outcome.canceled:  # aflyst efter timeout: send ikke igen
                outcome.seconds = self.clock() - started
                return outcome
            why = next(iter(outcome.problems.values()), "intet svar")
            log.warning(
                "Den gemte batch %s kan ikke bruges (udløbet, aflyst eller ukendt: %s) - feltet nulstilles, "
                "og bidderne sendes som en ny batch",
                batch_id,
                why,
            )
            self._notify(None)
            self.batch_id = None
        try:
            batch = self.client.messages.batches.create(requests=requests)
        except Exception as e:  # netværk, API-fejl osv.: alle bidder oversættes direkte
            blocked = account_problem(e)
            if blocked is not None:  # trin B8: hele batchen afvist pga. kontoen - ingen direkte kald
                raise blocked from e
            why = f"batchen kunne ikke sendes ({type(e).__name__})"
            log.error("Batchen kunne ikke sendes (%s: %s) - oversætter direkte", type(e).__name__, str(e)[:200])
            outcome = BatchOutcome(problems={r["custom_id"]: why for r in requests})
            outcome.seconds = self.clock() - started
            return outcome
        batch_id, status = batch.id, str(getattr(batch, "processing_status", ""))
        self._notify(batch_id)
        log.info("Batch %s sendt med %d bidder - spørger hvert %g. sekund", batch_id, len(requests), self.poll)
        outcome = self._wait(batch_id, status, requests)
        outcome.seconds = self.clock() - started
        return outcome

    def _wait(self, batch_id: str, status: str, requests: list[dict], first: bool = False) -> BatchOutcome:
        """Vent på batchen (højst `timeout`, så aflyses den) og hent svarene. first: spørg med det samme."""
        outcome = BatchOutcome()
        started = self.clock()
        next_log = started + self.log_every
        try:
            while status != "ended":
                now = self.clock()
                if now - started >= self.timeout:
                    outcome.canceled = True
                    status = self._cancel(batch_id, now - started)
                    break
                if not first:
                    self.sleep(self.poll)
                first = False
                batch = self._ask(batch_id)
                if batch is not None:
                    status = str(getattr(batch, "processing_status", ""))
                if self.clock() >= next_log:
                    next_log += self.log_every
                    waited = _duration(self.clock() - started)
                    if self.quiet:
                        last = _batch_status(self.last) if self.last is not None else "status ukendt"
                        log.info("Venter stadig på batch %s: %s ventet, %s", batch_id, waited, last)
                    else:
                        log.info("Venter stadig på batch %s: %s ventet", batch_id, waited)
        except BatchGone as e:
            log.warning("Batch %s: %s - bidderne oversættes uden den", batch_id, e)
            outcome.problems = {r["custom_id"]: str(e) for r in requests}
            return outcome
        if status == "ended":
            log.info("Batch %s er færdig efter %s - henter svarene", batch_id, _duration(self.clock() - started))
            self._results(batch_id, outcome)
        for r in requests:
            if r["custom_id"] not in outcome.replies and r["custom_id"] not in outcome.problems:
                outcome.problems[r["custom_id"]] = "manglede i batchens svar"
        return outcome

    def _cancel(self, batch_id: str, waited: float) -> str:
        """Aflys batchen og vent kort på, at den er "ended", så de færdige svar kan hentes."""
        log.warning(
            "Batch %s er ikke færdig efter %s (--batch-timeout) - aflyser den og oversætter resten direkte",
            batch_id,
            _duration(waited),
        )
        try:
            status = str(self._call("cancel", batch_id).processing_status)
        except Exception as e:
            log.error("Kunne ikke aflyse batch %s (%s: %s)", batch_id, type(e).__name__, str(e)[:200])
            return ""
        until = self.clock() + self.cancel_wait
        while status != "ended" and self.clock() < until:
            self.sleep(min(self.poll, 10))
            batch = self._ask(batch_id)
            if batch is not None:
                status = str(getattr(batch, "processing_status", ""))
        return status

    def _results(self, batch_id: str, outcome: BatchOutcome) -> None:
        def read() -> list:
            return list(self.client.messages.batches.results(batch_id))

        try:
            items = call_with_timeout(read, self.results_timeout)
        except Exception as e:  # alle bidder oversættes direkte
            blocked = account_problem(e)
            if blocked is not None:  # trin B8: id'et bliver stående, svarene hentes efter pausen
                raise blocked from e
            log.error("Kunne ikke hente svarene fra batch %s (%s: %s)", batch_id, type(e).__name__, str(e)[:200])
            return
        for item in items:
            result = item.result
            if result.type == "succeeded":
                outcome.replies[item.custom_id] = anthropic_reply(result.message)
            else:
                error = getattr(getattr(getattr(result, "error", None), "error", None), "type", "")
                outcome.problems[item.custom_id] = f"{result.type} i batchen" + (f" ({error})" if error else "")
        log.info("Batch %s: %d svar hentet (%d lykkedes)", batch_id, len(items), len(outcome.replies))


GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_BATCH_DONE = ("SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED")


# 18.12.2026 (Helium-test): undertekster har bandeord, vold og stoffer - Googles justerbare filtre slås fra.
# Kernebeskyttelser (fx børnesikkerhed) kan ikke slås fra; et blokeret bid giver en fejl og tæller som problem.
GEMINI_SAFETY_OFF = [
    {"category": c, "threshold": "BLOCK_NONE"}
    for c in (
        "HARM_CATEGORY_HARASSMENT",
        "HARM_CATEGORY_HATE_SPEECH",
        "HARM_CATEGORY_SEXUALLY_EXPLICIT",
        "HARM_CATEGORY_DANGEROUS_CONTENT",
    )
]
GEMINI_MAX_OUTPUT = 32768  # højt nok til, at tænkningen ikke æder hele svaret (Googles råd 18.12.2026)


def gemini_request(params: dict) -> dict:
    """chat_params (OpenAI-form) som en GenerateContentRequest i Googles eget format - til Googles batch og --native.

    JSON kun når chat_params beder om det (ikke ved --ekstra kompakt). Temperatur sendes ikke til gemini-helium,
    som ignorerer den (Googles migrationsnoter 18.12.2026).
    """
    system = next((m["content"] for m in params["messages"] if m["role"] == "system"), "")
    user = next((m["content"] for m in params["messages"] if m["role"] == "user"), "")
    config: dict = {"maxOutputTokens": GEMINI_MAX_OUTPUT}
    if params.get("response_format"):
        config["responseMimeType"] = "application/json"
    if "helium" not in str(params.get("model", "")):
        config["temperature"] = params.get("temperature", TEMPERATURE)
    if params.get("reasoning_effort"):
        config["thinkingConfig"] = {"thinkingLevel": params["reasoning_effort"]}
    return {
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "systemInstruction": {"parts": [{"text": system}]},
        "generationConfig": config,
        "safetySettings": GEMINI_SAFETY_OFF,
    }


class GeminiNative:
    """oversaet-test --native (18.12.2026): direkte kald til Googles egen API (models/{model}:generateContent).

    Bruges i stedet for den OpenAI-kompatible adresse, fordi kun Googles egen API kender tænkeniveauet "minimal"
    (Helium). http(metode, sti, json) -> dict kan skiftes ud i tests.
    """

    native = True

    def __init__(self, api_key: str, call_timeout: float = 300.0, http=None):
        self.api_key, self.call_timeout = api_key, call_timeout
        self.http = http or self._http

    def _http(self, method: str, path: str, body: dict | None = None) -> dict:
        import httpx2 as httpx

        r = httpx.request(
            method,
            f"{GEMINI_API}/{path}",
            json=body,
            headers={"x-goog-api-key": self.api_key},
            timeout=self.call_timeout,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:500]}")
        return r.json() if r.content else {}

    def generate(self, params: dict) -> Reply:
        response = self.http("POST", f"models/{params['model']}:generateContent", gemini_request(params))
        if not response.get("candidates"):  # blokeret af Googles filtre eller tomt svar
            raise RuntimeError(f"Google sendte intet svar: {str(response)[:300]}")
        return gemini_reply(response)


def gemini_reply(response: dict) -> Reply:
    """Et GenerateContentResponse (Googles eget format, fra batchen) som Reply. Tænke-dele springes over."""
    usage = response.get("usageMetadata") or {}
    inp = int(usage.get("promptTokenCount") or 0)
    cached = min(inp, int(usage.get("cachedContentTokenCount") or 0))
    think = int(usage.get("thoughtsTokenCount") or 0)
    out = int(usage.get("candidatesTokenCount") or 0) + think
    candidate = (response.get("candidates") or [{}])[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    finish = candidate.get("finishReason")
    return Reply(
        text,
        inp - cached,
        out,
        "ok" if finish in ("STOP", None) else str(finish).lower(),
        cache_read=cached,
        think_tokens=think,
    )


class GeminiBatchApi:
    """oversaet-test --batch-api med Gemini: bidderne sendes som én batch hos Google (halv pris, kun testtilstanden).

    Googles egen batch (models/{model}:batchGenerateContent) med bidderne direkte i kaldet (under 20 MB), fordi den
    OpenAI-kompatible adresse svarede 404 på upload af filen (7.12.2026). batches/{id} spørges hvert `poll` sekund,
    og svarene læses fra response.inlinedResponses. Googles mål er svar inden for 24 timer, men oftest hurtigere.
    Er batchen ikke færdig efter `timeout_minutes`, aflyses den, og resten oversættes direkte.
    Samme grænseflade som BatchApi: run(requests) med {"custom_id", "params"} (chat_params) -> BatchOutcome.
    http(metode, sti, json) -> dict kan skiftes ud i tests.
    """

    batch_id = None  # --batch-id findes kun for Anthropic

    def __init__(
        self,
        api_key: str,
        timeout_minutes: float = 90,
        sleep=time.sleep,
        clock=time.monotonic,
        poll: float = 30.0,
        log_every: float = 300.0,
        call_timeout: float = 120.0,
        http=None,
    ):
        self.api_key, self.timeout = api_key, max(0.0, timeout_minutes * 60)
        self.sleep, self.clock, self.poll, self.log_every = sleep, clock, poll, log_every
        self.call_timeout = call_timeout
        self.http = http or self._http

    def _http(self, method: str, path: str, body: dict | None = None) -> dict:
        import httpx2 as httpx

        r = httpx.request(
            method,
            f"{GEMINI_API}/{path}",
            json=body,
            headers={"x-goog-api-key": self.api_key},
            timeout=self.call_timeout,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:500]}")
        return r.json() if r.content else {}

    @staticmethod
    def _state(op: dict) -> str:
        state = str((op.get("metadata") or {}).get("state") or op.get("state") or "")
        return state.split("_STATE_")[-1] if "_STATE_" in state else state

    def run(self, requests: list[dict]) -> BatchOutcome:
        outcome = BatchOutcome()
        if not requests:
            return outcome
        started = self.clock()
        model = requests[0]["params"]["model"]
        body = {
            "batch": {
                "display_name": "oversaet-test",
                "input_config": {
                    "requests": {
                        "requests": [
                            {"request": gemini_request(r["params"]), "metadata": {"key": r["custom_id"]}}
                            for r in requests
                        ]
                    }
                },
            }
        }
        try:
            op = self.http("POST", f"models/{model}:batchGenerateContent", body)
        except Exception as e:
            why = f"batchen kunne ikke sendes ({type(e).__name__})"
            log.error("Googles batch kunne ikke sendes (%s: %s) - oversætter direkte", type(e).__name__, str(e)[:500])
            outcome.problems = {r["custom_id"]: why for r in requests}
            outcome.seconds = self.clock() - started
            return outcome
        name = op.get("name") or (op.get("metadata") or {}).get("name") or ""
        state = self._state(op)
        log.info("Googles batch %s sendt med %d bidder - spørger hvert %g. sekund", name, len(requests), self.poll)
        next_log = started + self.log_every
        while not op.get("done") and state not in GEMINI_BATCH_DONE:
            if self.clock() - started >= self.timeout:
                log.warning(
                    "Googles batch %s er ikke færdig efter %s (--batch-timeout) - aflyser den og oversætter direkte",
                    name,
                    _duration(self.clock() - started),
                )
                outcome.canceled = True
                try:
                    self.http("POST", f"{name}:cancel", {})
                except Exception as e:
                    log.error("Kunne ikke aflyse Googles batch %s (%s: %s)", name, type(e).__name__, str(e)[:200])
                break
            self.sleep(self.poll)
            try:
                op = self.http("GET", name)
                state = self._state(op)
                log.info("Googles batch %s: %s", name, state or "?")
            except Exception as e:
                log.warning("Kunne ikke spørge til Googles batch %s (%s: %s)", name, type(e).__name__, str(e)[:200])
            if self.clock() >= next_log:
                next_log += self.log_every
                log.info("Venter stadig på Googles batch %s: %s ventet", name, _duration(self.clock() - started))
        log.info("Googles batch %s: %s efter %s", name, state or "?", _duration(self.clock() - started))
        self._results(op, requests, outcome)
        for r in requests:
            if r["custom_id"] not in outcome.replies and r["custom_id"] not in outcome.problems:
                outcome.problems[r["custom_id"]] = f"manglede i Googles batch (status {state or '?'})"
        outcome.seconds = self.clock() - started
        return outcome

    def _results(self, op: dict, requests: list[dict], outcome: BatchOutcome) -> None:
        found = (op.get("response") or {}).get("inlinedResponses") or []
        if isinstance(found, dict):
            found = found.get("inlinedResponses") or []
        for i, item in enumerate(found):
            key = str(
                (item.get("metadata") or {}).get("key") or (requests[i]["custom_id"] if i < len(requests) else "")
            )
            try:
                if item.get("response"):
                    outcome.replies[key] = gemini_reply(item["response"])
                else:
                    outcome.problems[key] = f"fejl i Googles batch: {str(item.get('error'))[:200]}"
            except Exception as e:
                log.warning("Kunne ikke læse svar %s fra Googles batch (%s: %s)", key, type(e).__name__, str(e)[:200])
        if (op.get("response") or {}).get("responsesFile"):
            log.error("Googles batch lagde svarene i en fil - det understøtter testen ikke endnu")
        log.info("Googles batch: %d svar hentet", len(outcome.replies))


# --- klienter ------------------------------------------------------------------------------------------
def make_client(provider: str, cfg: Config):
    """Opret klienten til provideren. Rejser KeyMissing med en dansk besked, hvis nøglefilen mangler."""
    timeout = max(1.0, cfg.proofread_call_timeout_minutes * 60)
    if provider == "anthropic":
        path, env = cfg.anthropic_api_key_file, "ANTHROPIC_API_KEY_FILE"
    elif provider == "deepseek":
        path, env = cfg.deepseek_api_key_file, "DEEPSEEK_API_KEY_FILE"
    else:
        path, env = cfg.gemini_api_key_file, "GEMINI_API_KEY_FILE"
    key = read_key(path)
    if not key:
        why = "er en mappe, ikke en fil" if os.path.isdir(path) else "findes ikke, kan ikke læses eller er tom"
        raise KeyMissing(
            f"Nøglen til {PROVIDER_NAMES[provider]} mangler: {path} {why}. Læg nøglen i filen (se README under "
            f'"Testtilstand: oversæt en hel fil") eller ret {env} i .env. Driften er ikke påvirket.'
        )
    if provider == "anthropic":
        import anthropic

        return anthropic.Anthropic(api_key=key, timeout=anthropic.Timeout(timeout, connect=30.0), max_retries=2)
    import openai

    return openai.OpenAI(
        api_key=key, base_url=BASE_URLS[provider], timeout=openai.Timeout(timeout, connect=30.0), max_retries=2
    )


def _int(obj, name: str) -> int:
    return int(getattr(obj, name, 0) or 0)


def anthropic_params(
    model: str, effort: str | None, system: str, user: str, schema: dict | None = None, cache: bool | str = False
) -> dict:
    """Parametrene til messages.create - de samme i et direkte kald og i en Message Batch."""
    control = {"type": "ephemeral", "ttl": "1h"} if cache == "1h" else {"type": "ephemeral"}  # 1h: --ekstra cache1h
    sys_param = [{"type": "text", "text": system, "cache_control": control}] if cache else system
    return {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": sys_param,
        "messages": [{"role": "user", "content": user}],
        "output_config": (
            {"effort": effort or "medium"}
            if schema == TEXT_FORMAT  # --ekstra kompakt: fri tekst "nr|tekst", intet JSON-skema
            else {"effort": effort or "medium", "format": {"type": "json_schema", "schema": schema or OUTPUT_SCHEMA}}
        ),
    }


def anthropic_reply(response) -> Reply:
    """Et Anthropic-svar (direkte eller fra en Message Batch) som Reply."""
    usage = getattr(response, "usage", None)
    text = next((b.text for b in getattr(response, "content", []) if getattr(b, "type", "") == "text"), "")
    stop = getattr(response, "stop_reason", None)
    thinking = any(getattr(b, "type", "") == "thinking" for b in getattr(response, "content", []))
    think = _int(getattr(usage, "output_tokens_details", None), "thinking_tokens")  # 8.12.2026: tænkning betales
    return Reply(
        text,
        _int(usage, "input_tokens"),
        _int(usage, "output_tokens"),
        "ok" if stop in ("end_turn", None) else str(stop),
        _int(usage, "cache_read_input_tokens"),
        _int(usage, "cache_creation_input_tokens"),
        thinking,
        think_tokens=think,
    )


def chat_params(provider: str, model: str, effort: str | None, system: str, user: str, compact: bool = False) -> dict:
    """Parametrene til chat.completions.create - de samme i et direkte kald og i Googles batch.

    compact (--ekstra kompakt, 18.12.2026 også for Gemini): intet JSON-krav, svaret er linjer "nr|tekst".
    """
    params = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": TEMPERATURE,
    }
    if not compact:
        params["response_format"] = {"type": "json_object"}
    if provider == "gemini" and effort:
        params["reasoning_effort"] = effort
    return params


def ask_model(
    provider: str,
    client,
    model: str,
    effort: str | None,
    system: str,
    user: str,
    schema: dict | None = None,
    cache: bool = False,
) -> Reply:
    """Ét kald. cache=True: systeminstruksen markeres til Anthropics prompt-cache (samme for alle bidder)."""
    if provider == "anthropic":
        return anthropic_reply(client.messages.create(**anthropic_params(model, effort, system, user, schema, cache)))

    params = chat_params(provider, model, effort, system, user, compact=schema == TEXT_FORMAT)
    if getattr(client, "native", False):  # --native: Googles egen API (18.12.2026)
        return client.generate(params)
    response = client.chat.completions.create(**params)
    return openai_reply(response)


def openai_reply(response) -> Reply:
    """Et chat.completions-svar (OpenAI-kompatibelt: Gemini/DeepSeek, direkte eller fra Googles batch) som Reply."""
    usage = getattr(response, "usage", None)
    inp, visible = _int(usage, "prompt_tokens"), _int(usage, "completion_tokens")
    out = max(visible, _int(usage, "total_tokens") - inp)  # tænke-tokens tælles ikke altid med i completion_tokens
    # Automatisk cache (Gemini): de cachede tokens er en del af prompt_tokens og koster mindre.
    cached = min(inp, _int(getattr(usage, "prompt_tokens_details", None), "cached_tokens"))
    # Tænke-tokens: udbyderens eget tal, ellers forskellen mellem alt output og det synlige svar.
    think = _int(getattr(usage, "completion_tokens_details", None), "reasoning_tokens") or max(0, out - visible)
    choice = response.choices[0]
    finish = getattr(choice, "finish_reason", None)
    text = getattr(choice.message, "content", None) or ""
    return Reply(
        text,
        inp - cached,
        out,
        "ok" if finish in ("stop", None) else str(finish),
        cache_read=cached,
        think_tokens=think,
    )


FLEX_TIMEOUT = 900.0  # Flex svarer, når der er plads (mål 1-15 minutter): så længe ventes der på ét kald


FLEX_WAITS = (5, 10, 20, 40)  # sekunder mellem nye forsøg, når Flex-køen er fuld (503)


def is_busy(error: Exception) -> bool:
    """Googles "high demand"-afvisning (HTTP 503): Flex-køen er fuld lige nu."""
    return getattr(error, "status_code", None) == 503 or "Error code: 503" in str(error)


TIER_HEADER = "x-gemini-service-tier"  # Googles svarhoved med den takst, der faktisk behandlede kaldet


class TierClient:
    """Lægger service_tier (fx "flex") på alle chat-kald til en OpenAI-kompatibel klient - kun oversaet-test.

    seen: de takster, udbyderen selv oplyser - i svarhovedet x-gemini-service-tier eller i selve svaret
    (tomt, hvis den ikke oplyser det). counts: antal svar pr. oplyst takst. calls: antal svar i alt.

    Flex er "hvis der er plads": afviser Google et flex-kald med 503, ventes der FLEX_WAITS sekunder mellem nye
    forsøg (Googles anbefaling: 5 s, der fordobles). Er køen stadig fuld, sendes kaldet til standardtakst.
    busy: antal 503-afvisninger, waited: sekunder ventet, standard_calls: kald der endte på standardtakst,
    standard_tokens: deres tokens [ind uden cache, ud, cache-læs] - de koster fuld pris.
    """

    def __init__(self, client, tier: str, timeout: float = FLEX_TIMEOUT, sleep=None):
        with_options = getattr(client, "with_options", None)
        self._client = with_options(timeout=timeout) if callable(with_options) else client
        self.tier, self.seen, self.counts, self.calls = tier, set(), {}, 0
        self.busy, self.waited, self.standard_calls, self.standard_tokens = 0, 0.0, 0, [0, 0, 0]
        self._sleep, self._lock = sleep or (lambda seconds: time.sleep(seconds)), threading.Lock()
        self.chat = self.completions = self

    def _send(self, tier: str | None, kwargs: dict):
        """Ét kald. Returnerer (svar, takst fra svarhovedet eller None)."""
        completions = self._client.chat.completions
        extra = {} if tier is None else {"service_tier": tier}
        raw_api = getattr(completions, "with_raw_response", None)
        if raw_api is None:
            return completions.create(**extra, **kwargs), None
        raw = raw_api.create(**extra, **kwargs)  # den rigtige klient: hent svaret med svarhoveder
        return raw.parse(), raw.headers.get(TIER_HEADER)

    def create(self, **kwargs):
        standard = False
        try:
            response, header = self._send(self.tier, kwargs)
        except Exception as e:
            if self.tier != "flex" or not is_busy(e):
                raise
            response = None
            for wait in FLEX_WAITS:
                with self._lock:
                    self.busy += 1
                    self.waited += wait
                self._sleep(wait)
                try:
                    response, header = self._send(self.tier, kwargs)
                    break
                except Exception as again:
                    if not is_busy(again):
                        raise
            if response is None:  # køen er stadig fuld: standardtakst, så bidden ikke ender på engelsk
                with self._lock:
                    self.busy += 1
                log.warning("Flex er fuld efter %d ventetider - kaldet sendes til standardtakst", len(FLEX_WAITS))
                response, header = self._send(None, kwargs)
                standard = True
        got = header or getattr(response, "service_tier", None)
        with self._lock:
            self.calls += 1
            if standard:
                usage = getattr(response, "usage", None)
                inp, visible = _int(usage, "prompt_tokens"), _int(usage, "completion_tokens")
                cached = min(inp, _int(getattr(usage, "prompt_tokens_details", None), "cached_tokens"))
                self.standard_calls += 1
                self.standard_tokens[0] += inp - cached
                self.standard_tokens[1] += max(visible, _int(usage, "total_tokens") - inp)
                self.standard_tokens[2] += cached
            if got:
                got = str(got).strip().lower()
                self.seen.add(got)
                self.counts[got] = self.counts.get(got, 0) + 1
        return response

    def said(self) -> str:
        """Det, udbyderen oplyste om taksten, til rapporten."""
        if not self.counts:
            return "ikke oplyst (hverken i svarhovedet x-gemini-service-tier eller i svaret)"
        return ", ".join(f"{name} i {n} af {self.calls} svar" for name, n in sorted(self.counts.items()))

    def mismatch(self) -> bool:
        """Sandt, hvis udbyderen oplyste en anden takst end den ønskede i mindst ét svar."""
        return any(name != self.tier for name in self.counts)


# --- svar og kontekst ----------------------------------------------------------------------------------
def parse_lines(text: str) -> list:
    """Find {"lines": [...]} i svaret (tåler ```json-hegn omkring). Rejser ValueError ved ugyldigt svar."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("intet JSON-objekt i svaret")
    data = json.loads(text[start : end + 1])
    lines = data.get("lines") if isinstance(data, dict) else None
    if not isinstance(lines, list):
        raise ValueError('"lines" mangler eller er ikke en liste')
    return lines


TEXT_FORMAT = "text"  # schema-værdi: svaret er linjer "nr|tekst" (oversaet-test --ekstra kompakt, 8.12.2026)
COMPACT_RULE = (
    "Reply ONLY with one line per cue in the form <number>|<Danish text>, with exactly one line for every number "
    'in "lines" and no others - no JSON, no other text. Write a line break inside a cue as \\n.'
)
_JSON_RULE = re.compile(r'Reply ONLY with JSON of the form \{"lines".*?and no others\.', re.S)
_JSON_ASK = 'reply with JSON {"lines":[{"i":..,"da":".."}]}.'
_COMPACT_ASK = "reply with one line per cue: <number>|<Danish text>."


def compact_system(system: str) -> str:
    """Systeminstruksen med svarformatet "nr|tekst" i stedet for JSON (--ekstra kompakt)."""
    return _JSON_RULE.sub(lambda _m: COMPACT_RULE, system)


_POSITION = re.compile(r"^\{\\an\d\}")


def restore_position(en: str, da: str) -> str:
    """Sæt den engelske replik placeringskode (fx {\\an5} = midt på skærmen) foran den danske, hvis den mangler."""
    m = _POSITION.match(en or "")
    return m.group(0) + da if m and da and not _POSITION.match(da) else da


def parse_compact(text: str) -> list:
    """Linjer "nr|tekst" som samme liste som parse_lines. En linje uden "nr|" hører til replikken før.

    Er svaret et JSON-objekt (modellen holdt fast i det gamle format), læses det med parse_lines.
    """
    if text.lstrip().lstrip("`").removeprefix("json").lstrip().startswith("{"):
        return parse_lines(text)  # svarede modellen alligevel med JSON, bruges det (ingen omkørsel)
    items: list[dict] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        m = re.match(r"^\s*(\d+)\s*\|(.*)$", line)
        if m:
            da = re.sub(r"\\+n", "\\n", m.group(2).strip())  # \\n og \\\\n er begge et linjeskift
            if "\\" in _POSITION.sub("", da).replace("\\n", ""):  # set 8.12.2026: "chauffører\\still" - kør om
                raise ValueError(f"replik {m.group(1)} har en ukendt kode med \\ ({da[:40]})")
            items.append({"i": int(m.group(1)), "da": da})
        elif line.strip() and items and not line.strip().startswith("```"):
            items[-1]["da"] += "\n" + line.strip()
    if not items:
        raise ValueError('ingen linjer på formen "nr|tekst" i svaret')
    return items


def clean_da(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\\n", "\n")
    return "\n".join(line.strip() for line in text.split("\n") if line.strip())


def valid_lines(lines: list, wanted: set[int], empty_ok: set[int] = frozenset()) -> tuple[dict[int, str], list[str]]:
    """Gyldige oversættelser {nummer: tekst} og en liste med problemer (manglende, ekstra eller tomme numre).

    empty_ok: numre, der må få tom tekst eller mangle i svaret (v4: replikker, der kun består af fyldlyde).
    """
    found: dict[int, str] = {}
    extra: list = []
    empty: list[int] = []
    for item in lines:
        i = item.get("i") if isinstance(item, dict) else None
        da = item.get("da") if isinstance(item, dict) else None
        if not isinstance(i, int) or isinstance(i, bool) or i not in wanted:
            extra.append(i)
            continue
        if isinstance(da, str) and i in empty_ok and not plain(clean_da(da)).strip():
            found.setdefault(i, "")
            continue
        if not isinstance(da, str) or not plain(clean_da(da)).strip():
            empty.append(i)
            continue
        found.setdefault(i, clean_da(da))
    for i in empty_ok & wanted:
        if i not in found and i not in empty:
            found[i] = ""  # en udeladt fyldlyd tæller som tom - intet genforsøg
    problems = []
    missing = sorted(wanted - found.keys() - set(empty))
    if missing:
        problems.append("mangler " + _numbers(missing))
    if empty:
        problems.append("tomme " + _numbers(sorted(empty)))
    if extra:
        problems.append("ekstra " + ", ".join(str(x) for x in extra[:5]))
    return found, problems


def _numbers(nums: list[int]) -> str:
    shown = ", ".join(str(n) for n in nums[:8])
    return shown + (f" (+{len(nums) - 8})" if len(nums) > 8 else "")


SENTENCE_START = '.!?-:"\n…♪(['


def _words(text: str):
    """(ord, står først i en sætning) for hvert ord i teksten."""
    text = plain(text)
    for m in WORD_RE.finditer(text):
        before = text[: m.start()].rstrip(" \t")
        yield m.group(0), not before or before[-1] in SENTENCE_START


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[\w']+", plain(text).lower()))  # med tal, så "Rum 12" og "Rum 14" er forskellige


def find_names(en: list[str]) -> set[str]:
    """Ord med stort begyndelsesbogstav midt i en sætning, som aldrig står med småt i filen."""
    caps, lower = set(), set()
    for text in en:
        for w, first in _words(text):
            if w[0].islower():
                lower.add(w.lower())
            elif not first and len(w) > 1:
                caps.add(w)
    return {w for w in caps if w.lower() not in lower | NOT_NAMES | INTERJECTIONS}


class Glossary:
    """De seneste par (en -> da) med navne eller faste udtryk (korte replikker, der går igen i filen)."""

    def __init__(self, en: list[str]):
        names = find_names(en)
        counts = Counter(_norm(t) for t in en)
        self.names = [{w for w, _ in _words(t) if w in names} for t in en]  # navnene i hver replik
        self.norms = [_norm(t) for t in en]
        self.useful = [
            bool(self.names[p]) or (counts[self.norms[p]] >= 2 and 0 < len(self.norms[p].split()) <= 6)
            for p in range(len(en))
        ]

    def pairs(
        self,
        en: list[str],
        da: list[str | None],
        before: int,
        skip_from: int,
        fallback: set[int],
        upto: int | None = None,
    ) -> list:
        """De seneste nyttige par før replik `before`.

        upto (6.12.2026): bidden er replik before..upto-1, og kun par, der har noget med den at gøre, tages med:
        et navn til fælles med biddens replikker, eller præcis samme replik som en af dem. Hver replik kun én
        gang (den seneste oversættelse). Uden upto: alle nyttige par, som før.
        """
        wanted_names: set[str] | None = None
        wanted_norms: set[str] = set()
        if upto is not None:
            wanted_names = set().union(*self.names[before:upto]) if upto > before else set()
            wanted_norms = set(self.norms[before:upto])
        out, seen = [], set()
        for pos in range(before - 1, -1, -1):
            if len(out) >= GLOSSARY_SIZE:
                break
            if pos >= skip_from or pos in fallback or da[pos] is None or not self.useful[pos]:
                continue
            if wanted_names is not None:
                if not (self.names[pos] & wanted_names or self.norms[pos] in wanted_norms):
                    continue
                if self.norms[pos] in seen:
                    continue
                seen.add(self.norms[pos])
            out.append({"en": en[pos], "da": da[pos]})
        return out[::-1]


def build_user(
    en: list[str],
    da: list[str | None],
    start: int,
    end: int,
    glossary: list,
    notes: list[str] | None = None,
    budgets: list[int | None] | None = None,
) -> str:
    """notes: de engelske replikker med talernavne som note ("[Rick] Let's go."), sendes i stedet for en (trin B4).

    budgets (9.12.2026, --ekstra tegnbudget): loft over antal tegn pr. replik; sendes som "max" i "lines".
    """
    before = range(max(0, start - CONTEXT_BEFORE), start)
    en = notes or en
    payload = {
        "glossary": glossary,
        # 6.12.2026: også uden færdig dansk tekst (batch og parallelle bidder) - så halve sætninger kan forstås
        "context_before": [{"i": p + 1, "en": en[p]} | ({"da": da[p]} if da[p] is not None else {}) for p in before],
        "lines": [
            {"i": p + 1, "en": en[p]} | ({"max": budgets[p]} if budgets and budgets[p] is not None else {})
            for p in range(start, end)
        ],
        "context_after": [{"i": p + 1, "en": en[p]} for p in range(end, min(len(en), end + CONTEXT_AFTER))],
    }
    return (
        f'Translate the {end - start} cues in "lines" (numbers {start + 1}-{end}) into Danish and reply with JSON '
        '{"lines":[{"i":..,"da":".."}]}. "glossary", "context_before" and "context_after" are context only.\n\n'
        + json.dumps(payload, ensure_ascii=False)
    )


# --- ordliste og tomme replikker ------------------------------------------------------------------------
def make_glossary(
    provider: str,
    client,
    model: str,
    effort: str | None,
    en: list[str],
    context: str | None,
    previous: ordliste.Wordlist | None,
    timeout: float,
    on_usage=None,
    speakers: list[str] | None = None,
    notes: list[str] | None = None,
    reuse: bool = False,
    batch_api: BatchApi | None = None,
    keep_nicknames: bool = False,
) -> ordliste.Wordlist | None:
    """Ordlisten pr. film med ét kald til samme model som oversættelsen. None (med en WARNING) ved fejl.

    speakers/notes: talernavne fra en HI-kilde (trin B4), så tiltalen (address) bliver bedre.
    reuse (GLOSSARY_REUSE): har serien en ordliste, bedes der kun om det nye - og slet ikke, uden nye navne.
    batch_api (GLOSSARY_BATCH, kun Anthropic): kaldet sendes som en Message Batch med ét kald (halv pris). Giver
        batchen intet svar (fejl, timeout), kaldes der direkte bagefter. on_usage får så BATCH_FACTOR som 6. værdi.
    """

    blocked: list[AccountBlocked] = []
    batch = {"used": False, "seconds": 0.0}

    def ask(system: str, user: str, schema: dict) -> Reply:
        try:
            if batch_api is not None and provider == "anthropic":
                log.info("Ordliste: kaldet sendes som batch til halv pris")
                params = anthropic_params(model, effort, system, user, schema)
                outcome = batch_api.run([{"custom_id": GLOSSARY_BATCH_ID, "params": params}])
                batch["seconds"] += outcome.seconds
                reply = outcome.replies.get(GLOSSARY_BATCH_ID)
                if reply is not None:
                    batch["used"] = True
                    return reply
                log.warning(
                    "Ordliste: batchen gav intet svar (%s) - kalder direkte",
                    outcome.problems.get(GLOSSARY_BATCH_ID, "intet svar"),
                )
            return call_with_timeout(ask_model, timeout, provider, client, model, effort, system, user, schema)
        except Exception as e:
            problem = account_problem(e)
            if problem is not None:
                blocked.append(problem)
            raise

    def usage(inp: int, out: int) -> None:
        if on_usage is None:
            return
        if batch["used"]:
            on_usage(model, inp, out, 0, 0, BATCH_FACTOR)
        else:
            on_usage(model, inp, out, 0, 0)

    wl = ordliste.build(
        ask, en, context, previous, usage, speakers, notes, find_names(en) if reuse else None, keep_nicknames
    )
    if blocked:  # trin B8: kontoen er afvist - stop titlen i stedet for at oversætte uden ordliste
        raise blocked[0]
    if wl is not None:
        wl.batched, wl.waited = batch["used"], batch["seconds"]
        wl.cost = model_price(model, wl.input_tokens, wl.output_tokens, factor=BATCH_FACTOR if wl.batched else 1.0)
    return wl


def speaker_notes(hi_result, version: str) -> list[str] | None:
    """Talernavnene som note i modellens input - kun med prompt v4, som forklarer noten (trin B4)."""
    return hi_result.notes if version == "v4" and hi_result.speakers else None


def filler_positions(en: list[str], version: str) -> set[int]:
    """v4: positioner, hvor replikken kun er fyldlyde/interjektioner (checks.FILLER) og må få tom tekst."""
    return {p for p, t in enumerate(en) if only_filler(t)} if version == "v4" else set()


def drop_empty(da: list[str], fallback: list[int]) -> tuple[list[int], list[int]]:
    """Positioner der beholdes (tomme replikker fjernes) og fallback-positionerne omregnet til de nye positioner."""
    kept = [p for p, t in enumerate(da) if plain(t).strip()]
    new = {p: i for i, p in enumerate(kept)}
    return kept, sorted(new[p] for p in fallback if p in new)


# --- oversættelse --------------------------------------------------------------------------------------
def translate_all(
    en: list[str],
    provider: str,
    client,
    model: str,
    effort: str | None,
    batch: int,
    call_timeout: float,
    fallback_model: str | None = None,
    on_usage=None,
    deadline: float | None = None,
    clock=time.monotonic,
    system: str | None = None,
    parallel: int = 1,
    empty_ok: set[int] = frozenset(),
    cache: bool | None = None,
    notes: list[str] | None = None,
    batch_api: BatchApi | None = None,
    first_direct: bool = True,
    compact: bool = False,
    budgets: list[int | None] | None = None,
) -> TranslateResult:
    """Oversæt alle replikker i bidder.

    fallback_model: afvises en bid (refusal) også efter halvering, prøves den med denne model.
    on_usage(model, tokens_ind, tokens_ud, cache_læs, cache_skriv): kaldes efter hvert svar (budgettet i driften).
    deadline: tidspunkt (efter clock) hvor oversættelsen stopper; resten beholder den engelske tekst.
    system: systeminstruksen (standard v3 uden kontekst).
    cache: marker systeminstruksen til Anthropics prompt-cache (PROMPT_CACHE). None: kun en anden instruks end v3.
    parallel: så mange bidder sendes samtidig (tråde). De danske "foregående" linjer sendes kun, når de er færdige.
    empty_ok: positioner (0-baseret), der må få tom tekst (v4: kun fyldlyde).
    notes: samme replikker med talernavne som note (hi.HiResult.notes); kun i modellens input, aldrig i filen.
    batch_api: oversaet-test --batch-api og driften med BATCH_API=true (Anthropic): bid 1 direkte, resten som én
        Message Batch; bidder, der fejler i batchen, oversættes bagefter direkte. Batchens tokens tælles i
        result.batch, ikke i on_usage (de koster BATCH_FACTOR).
    """
    n = len(en)
    da: list[str | None] = [None] * n
    result = TranslateResult(da=[])
    fallback: set[int] = set()
    glossary = Glossary(en)
    system = system or SYSTEM_PROMPT
    if cache is None:
        cache = system != SYSTEM_PROMPT
    lock = threading.RLock()  # bogføring (tokens, budget, da, fallback) fra flere tråde

    def attempt(start: int, end: int, use_model: str = model) -> tuple[dict[int, str], list[str], bool]:
        """Ét kald for replik start..end-1. Returnerer (gyldige oversættelser, problemer, afvist med refusal)."""
        timeout = call_timeout if deadline is None else min(call_timeout, deadline - clock())
        if timeout <= 0:
            result.timed_out = True
            return {}, ["tidsgrænsen for hele filen er nået"], False
        with lock:
            pairs = glossary.pairs(en, da, start, start - CONTEXT_BEFORE, fallback, end)
            user = build_user(en, da, start, end, pairs, notes, budgets)
            if compact:
                user = user.replace(_JSON_ASK, _COMPACT_ASK)
            result.calls += 1
        try:
            reply = call_with_timeout(
                ask_model,
                timeout,
                provider,
                client,
                use_model,
                effort,
                system,
                user,
                TEXT_FORMAT if compact else None,
                cache,
            )
        except TimeoutError:
            return {}, [f"intet svar inden for {timeout:g} sekunder (timeout)"], False
        except Exception as e:  # netværk, API-fejl osv.
            blocked = account_problem(e)
            if blocked is not None:  # trin B8: udgiftsgrænse/nøglefejl - stop hele titlen, ingen engelsk fallback
                raise blocked from e
            return {}, [f"fejl fra {PROVIDER_NAMES[provider]}: {type(e).__name__}: {str(e)[:200]}"], False
        with lock:
            result.input_tokens += reply.input_tokens
            result.output_tokens += reply.output_tokens
            result.cache_read += reply.cache_read
            result.cache_write += reply.cache_write
            result.thinking_calls += int(reply.thinking)
            result.think_tokens += reply.think_tokens
            used = result.usage.setdefault(use_model, [0, 0, 0, 0])
            used[0] += reply.input_tokens
            used[1] += reply.output_tokens
            used[2] += reply.cache_read
            used[3] += reply.cache_write
            if on_usage is not None:
                on_usage(use_model, reply.input_tokens, reply.output_tokens, reply.cache_read, reply.cache_write)
        return check(reply, start, end)

    def check(reply: Reply, start: int, end: int) -> tuple[dict[int, str], list[str], bool]:
        """Kontrollen af et svar - den samme for direkte svar og svar fra en Message Batch."""
        if reply.stop != "ok":
            return {}, [f"svaret blev afbrudt (stop={reply.stop})"], reply.stop == "refusal"
        try:
            lines = parse_compact(reply.text) if compact else parse_lines(reply.text)
        except (ValueError, TypeError) as e:
            return {}, [f"ugyldigt svar ({e})" if compact else f"ugyldig JSON ({e})"], False
        wanted = set(range(start + 1, end + 1))
        return (*valid_lines(lines, wanted, {p + 1 for p in empty_ok if start <= p < end}), False)

    def keep(found: dict[int, str]) -> None:
        with lock:
            for i, text in found.items():
                da[i - 1] = text

    def run(start: int, end: int, label: str) -> None:
        found, problems, _ = attempt(start, end)
        if not problems:
            keep(found)
            return
        log.warning("Bid %s (replik %d-%d): %s - prøver igen", label, start + 1, end, "; ".join(problems))
        found, problems, refused = attempt(start, end)
        if not problems:
            keep(found)
            return
        if end - start < 2:
            last_try(start, end, found, problems, refused)
            return
        mid = (start + end + 1) // 2
        log.warning(
            "Bid %s (replik %d-%d): %s - prøver igen delt i to: %d-%d og %d-%d",
            label,
            start + 1,
            end,
            "; ".join(problems),
            start + 1,
            mid,
            mid + 1,
            end,
        )
        for a, b in ((start, mid), (mid, end)):
            found, problems, refused = attempt(a, b)
            if problems:
                last_try(a, b, found, problems, refused)
            else:
                keep(found)

    def last_try(start: int, end: int, found: dict[int, str], problems: list[str], refused: bool) -> None:
        """Afvist (refusal) også efter halvering: prøv med fallback-modellen, før replikkerne beholder engelsk."""
        if refused and fallback_model and fallback_model != model:
            log.warning(
                "Replik %d-%d blev afvist af %s også efter halvering - prøver med fallback-modellen %s",
                start + 1,
                end,
                model,
                fallback_model,
            )
            keep(found)
            missing = [p for p in range(start, end) if da[p] is None]
            if not missing:
                return
            a, b = missing[0], missing[-1] + 1
            found, problems, _ = attempt(a, b, fallback_model)
            if not problems:
                keep(found)
                result.by_fallback += b - a
                log.info("Replik %d-%d er oversat med fallback-modellen %s", a + 1, b, fallback_model)
                return
            problems = [f"også {fallback_model}: " + "; ".join(problems)]
            start, end = a, b
        give_up(start, end, found, problems)

    def give_up(start: int, end: int, found: dict[int, str], problems: list[str]) -> None:
        """Behold de gyldige oversættelser; resten beholder den engelske tekst."""
        keep(found)
        with lock:
            missing = [p for p in range(start, end) if da[p] is None]
            if missing:
                log.error(
                    "Replik %s beholder den engelske tekst (%s)",
                    _numbers([p + 1 for p in missing]),
                    "; ".join(problems),
                )
                for p in missing:
                    da[p] = en[p]
                    fallback.add(p)

    size = max(1, batch)
    starts = list(range(0, n, size))
    result.batches = len(starts)
    stop = threading.Event()  # tidsgrænsen er nået (eller kontoen er afvist): start ingen nye bidder
    blocked: list[AccountBlocked] = []  # trin B8: Anthropic afviser kontoen - hele titlen stoppes bagefter

    def one_batch(k: int, start: int) -> None:
        end = min(n, start + size)
        label = f"{k}/{len(starts)}"
        if stop.is_set():
            return
        if deadline is not None and clock() >= deadline:
            result.timed_out = True
            stop.set()
            log.warning("Tidsgrænsen er nået ved bid %s - replik %d og frem oversættes ikke", label, start + 1)
            return
        log.info("Oversætter bid %s (replik %d-%d) med %s", label, start + 1, end, model)
        try:
            run(start, end, label)
        except AccountBlocked as e:
            with lock:
                blocked.append(e)
            stop.set()
            return
        except Exception:  # aldrig lade én bid stoppe resten
            log.exception("Uventet fejl i bid %s - replikkerne beholder den engelske tekst", label)
        with lock:
            for p in range(start, end):
                if da[p] is None:
                    da[p] = en[p]
                    fallback.add(p)

    def via_batch() -> list[tuple[int, int]]:
        """--batch-api: bid 1 direkte, resten som én Message Batch. Returnerer de bidder, der skal oversættes direkte.

        Kontekst og glossary-par for bidderne i batchen bygges kun af det, der findes ved afsendelsen (bid 1).
        Ventetiden på batchen tæller ikke med i deadline (driften: TRANSLATE_TIMEOUT_MINUTES).
        """
        nonlocal deadline
        stats = result.batch = BatchStats()
        if first_direct:
            one_batch(1, starts[0])
            rest = list(enumerate(starts, start=1))[1:]
        else:  # oversaet-test --ekstra alt-batch (8.12.2026): også bid 1 i batchen
            rest = list(enumerate(starts, start=1))
        if not rest or stop.is_set():
            return rest
        requests = []
        for k, start in rest:
            end = min(n, start + size)
            pairs = glossary.pairs(en, da, start, start - CONTEXT_BEFORE, fallback, end)
            user = build_user(en, da, start, end, pairs, notes, budgets)
            if compact:
                user = user.replace(_JSON_ASK, _COMPACT_ASK)
            params = (
                anthropic_params(model, effort, system, user, TEXT_FORMAT if compact else None, cache)
                if provider == "anthropic"
                else chat_params(provider, model, effort, system, user, compact)
            )
            requests.append({"custom_id": str(k), "params": params})
        stats.sent = len(requests)
        stats.reused = bool(batch_api.batch_id)
        if not stats.reused:
            result.calls += len(requests)
            log.info(
                "Sender bid %d-%d (replik %d-%d) som én batch med %s", rest[0][0], len(starts), rest[0][1] + 1, n, model
            )
        outcome = batch_api.run(requests)
        if stats.reused and not batch_api.batch_id:  # den gemte batch kunne ikke bruges - en ny er sendt
            stats.reused = False
            result.calls += len(requests)
        stats.seconds, stats.canceled = outcome.seconds, outcome.canceled
        if deadline is not None:
            deadline += outcome.seconds
        again = []
        for k, start in rest:
            end = min(n, start + size)
            reply = outcome.replies.get(str(k))
            if reply is None:
                problems = [outcome.problems.get(str(k), "manglede i batchens svar")]
            else:
                stats.input_tokens += reply.input_tokens
                stats.output_tokens += reply.output_tokens
                stats.cache_read += reply.cache_read
                stats.cache_write += reply.cache_write
                stats.think_tokens += reply.think_tokens
                found, problems, _ = check(reply, start, end)
                if not problems:
                    keep(found)
                    stats.ok += 1
                    continue
            log.warning(
                "Bid %d/%d (replik %d-%d) fra batchen: %s - oversættes direkte",
                k,
                len(starts),
                start + 1,
                end,
                "; ".join(problems),
            )
            again.append((k, start))
        stats.direct_after = len(again)
        log.info(
            "Batch: %d bidder %s, %d lykkedes, %d oversættes direkte, ventetid %s",
            stats.sent,
            "hentet" if stats.reused else "sendt",
            stats.ok,
            stats.direct_after,
            _duration(stats.seconds),
        )
        return again

    todo = via_batch() if batch_api is not None else list(enumerate(starts, start=1))
    if parallel <= 1 or len(todo) <= 1:
        for k, start in todo:
            one_batch(k, start)
            if stop.is_set():
                break
    else:
        # Bidderne sendes i rækkefølge; højst `parallel` ad gangen. Fejl i én bid stopper ikke de andre.
        with ThreadPoolExecutor(max_workers=parallel, thread_name_prefix="bid") as pool:
            for future in [pool.submit(one_batch, k, start) for k, start in todo]:
                future.result()
    if blocked:
        raise blocked[0]
    for p in range(n):
        if da[p] is None:
            da[p] = en[p]
            fallback.add(p)
    if compact:  # 8.12.2026: i nr|tekst-formatet tabte Opus {\an5} på ca. 10 % af replikkerne - sæt dem på igen
        da = [restore_position(en[p], t) if t is not None else None for p, t in enumerate(da)]
    result.da = [t if t is not None else en[p] for p, t in enumerate(da)]
    result.fallback = sorted(fallback)
    return result


# --- testtilstanden ------------------------------------------------------------------------------------
def _duration(seconds: float) -> str:
    m, s = divmod(int(round(seconds)), 60)
    return f"{m} min {s} s" if m else f"{s} s"


def run_translate_test(
    cfg: Config,
    en_path: str,
    out: str,
    provider: str,
    model: str,
    effort: str | None = None,
    batch: int = 50,
    client=None,
    clock=time.monotonic,
    prompt: str = "v3",
    context: bool = False,
    glossary: bool = False,
    tmdb_id: str | None = None,
    parallel: int = 1,
    http=None,
    hi_clean: bool = True,
    show_context: bool = False,
    batch_api: bool = False,
    batch_timeout: float = 90,
    sleep=time.sleep,
    batch_id: str | None = None,
    extras: tuple[str, ...] = (),
    glossary_model: str | None = None,
    glossary_effort: str | None = None,
    service_tier: str | None = None,
    fix_round: bool = False,
    native: bool = False,
) -> int:
    """show_context (--vis-kontekst): filmkonteksten og ordlisten (termer og tiltaler) skrives øverst i rapporten.

    batch_api (--batch-api, anthropic og gemini): bid 2 og frem sendes som én batch (50 % rabat) - Anthropics Message
    Batches eller Googles OpenAI-kompatible batch (GeminiBatchApi, 7.12.2026); batch_timeout
    (--batch-timeout) er minutter, før batchen aflyses, og resten oversættes direkte.
    batch_id (--batch-id, kun anthropic): send ingen batch, men hent svarene for bid 2 og frem fra en eksisterende
    batch (fx en, der allerede er betalt); bidder, der mangler eller fejler, oversættes direkte som ved --batch-api.
    service_tier (--service-tier, kun gemini, 7.12.2026): Googles takst for alle kald; "flex" er halv pris mod
    svingende svartid, og prisen i rapporten regnes med FLEX_FACTOR.
    fix_round (--rettelse, 7.12.2026): kør driftens rettelsesrunde på de flagede replikker med samme model, skriv
    den rettede fil, og vis runden for sig i rapporten.
    """
    if service_tier and provider != "gemini":
        log.error("--service-tier virker kun med --provider gemini, ikke %s - kør uden --service-tier", provider)
        return 2
    if os.path.abspath(out) == os.path.abspath(en_path):
        log.error("--out må ikke være den samme fil som --en")
        return 2
    if os.path.exists(out):
        log.error("%s findes allerede - vælg et nyt filnavn", out)
        return 2
    if provider not in PROVIDERS:
        log.error("Ukendt provider %r - brug %s", provider, ", ".join(PROVIDERS))
        return 2
    if batch_api and batch_id:
        log.error("Brug enten --batch-api (send en ny batch) eller --batch-id (hent en eksisterende), ikke begge")
        return 2
    if batch_id and provider != "anthropic" or batch_api and provider not in ("anthropic", "gemini"):
        flag = "--batch-api" if batch_api else "--batch-id"
        log.error(
            "%s virker kun med --provider anthropic (Anthropics Message Batches)"
            + (" eller gemini (Googles batch)" if flag == "--batch-api" else "")
            + ", ikke %s - kør uden %s",
            flag,
            provider,
            flag,
        )
        return 2
    if prompt not in ("v3", "v4"):
        log.error("Ukendt --prompt %r - brug v3 eller v4", prompt)
        return 2
    unknown = [x for x in extras if x not in EXTRAS]
    if unknown:
        log.error("Ukendt --ekstra %s - brug %s (adskilt med komma)", ", ".join(unknown), ", ".join(EXTRAS))
        return 2
    try:
        en_cues = read_file(en_path)
    except OSError as e:
        log.error("Kan ikke læse den engelske fil %s (%s)", en_path, e.strerror or type(e).__name__)
        return 2
    if not en_cues:
        log.error("Der er ingen replikker i %s", en_path)
        return 2
    hi_result = hi.clean(en_cues, drop_lyrics=cfg.drop_lyrics) if hi_clean else hi.passthrough(en_cues)
    # Kilden vurderes efter samme regel som i driften, også med --hi off (så tælles der uden at rense).
    hi_stats = hi_result.stats if hi_clean else hi.clean(en_cues, quiet=True, drop_lyrics=cfg.drop_lyrics).stats
    _, en_kind = hi.source_kind(hi_stats, hi.hi_filename(en_path), os.path.basename(en_path))
    en_cues = hi_result.cues
    if not en_cues:
        log.error("Der er ingen replikker tilbage i %s efter HI-rensningen", en_path)
        return 2
    if client is None:
        try:
            client = make_client(provider, cfg)
        except KeyMissing as e:
            log.error("%s", e)
            return 2
        if native and provider == "gemini":  # 18.12.2026: Googles egen API i stedet for den OpenAI-kompatible
            client = GeminiNative(getattr(client, "api_key", ""), max(1.0, cfg.proofread_call_timeout_minutes * 60))
    if effort and provider == "deepseek":
        log.warning("--effort bruges ikke hos DeepSeek og ignoreres")
        effort = None
    tier = None
    raw_client = client  # Googles batch bruger klienten uden takst-indpakning
    if service_tier:
        client = tier = TierClient(client, service_tier)
    price_factor = FLEX_FACTOR if service_tier == "flex" else 1.0
    parallel = max(1, parallel)
    on = {True: "on", False: "off"}
    switches = f"prompt {prompt}, kontekst {on[context]}, ordliste {on[glossary]}, parallel {parallel}"
    cache = cfg.prompt_cache and provider == "anthropic"
    switches += f", prompt-cache {on[cache]}, hi {on[hi_clean]}"
    if batch_api:
        switches += f", batch-api on (timeout {batch_timeout:g} min)"
    if batch_id:
        switches += f", batch-id {batch_id}"
    if extras:
        switches += f", ekstra {'+'.join(extras)}"
    if glossary_model:
        switches += f", ordliste med {glossary_model}" + (f" ({glossary_effort})" if glossary_effort else "")
    if service_tier:
        switches += f", takst {service_tier}"
    if fix_round:
        switches += ", rettelsesrunde on"
    if native:
        switches += ", Googles egen API"
    if "kompakt" in extras and provider == "deepseek":
        log.error("--ekstra kompakt virker kun med --provider anthropic eller gemini")
        return 2
    if native and (provider != "gemini" or service_tier):
        log.error("--native virker kun med --provider gemini og uden --service-tier")
        return 2

    started = clock()
    log.info("oversaet-test: %d replikker, %s/%s, bidder af %d, %s", len(en_cues), provider, model, batch, switches)
    en = [c.text for c in en_cues]
    notes = speaker_notes(hi_result, prompt)
    # 9.12.2026 (læsetid): loft over antal tegn på replikker, der er for hurtige - også efter en forlængelse
    char_budgets = laesetid.budgets(en_cues, with_extend="forlaeng" in extras) if "tegnbudget" in extras else None
    call_timeout = max(1.0, cfg.proofread_call_timeout_minutes * 60)
    if service_tier == "flex":
        call_timeout = max(call_timeout, FLEX_TIMEOUT)

    ctx_text = None
    if context:
        ctx_text = _test_context(cfg, tmdb_id, http)
    wordlist = None
    try:
        if glossary:
            wordlist = make_glossary(
                provider,
                client,
                glossary_model or model,
                glossary_effort or effort,
                en,
                ctx_text,
                None,
                call_timeout,
                None,
                hi_result.speakers,
                hi_result.notes,
                keep_nicknames="navne" in extras,
                batch_api=(
                    BatchApi(
                        client,
                        min(batch_timeout, GLOSSARY_BATCH_TIMEOUT_MINUTES),
                        sleep=sleep,
                        clock=clock,
                        poll=GLOSSARY_BATCH_POLL,
                    )
                    if batch_api and not batch_id and cfg.glossary_batch and provider == "anthropic"
                    else None
                ),
            )
        system = build_system(prompt, provider, ctx_text, wordlist, extras)
        if "kompakt" in extras:
            system = compact_system(system)
        res = translate_all(
            en,
            provider,
            client,
            model,
            effort,
            batch,
            call_timeout,
            system=system,
            parallel=parallel,
            empty_ok=filler_positions(en, prompt),
            cache="1h" if cache and "cache1h" in extras else cache,
            notes=notes,
            first_direct="alt-batch" not in extras,
            compact="kompakt" in extras,
            budgets=char_budgets,
            batch_api=(
                GeminiBatchApi(getattr(raw_client, "api_key", ""), batch_timeout, sleep=sleep, clock=clock)
                if batch_api and provider == "gemini"
                else BatchApi(client, batch_timeout, sleep=sleep, clock=clock, batch_id=batch_id)
                if batch_api or batch_id
                else None
            ),
        )
    except AccountBlocked as e:  # trin B8: ingen fil med engelsk tekst
        log.error("%s - oversaet-test er stoppet, og %s er ikke skrevet", e.reason, out)
        return 2
    kept, fallback = drop_empty(res.da, res.fallback)
    da_cues: list[Cue] = [replace(en_cues[p], text=res.da[p]) for p in kept]
    speed_lines = [f"Læsehastighed engelsk: {laesetid.speed(en_cues).text()}"]
    if "tegnbudget" in extras:  # 9.12.2026: forkortede replikker samlet på én linje over 42 tegn deles i to
        split = [laesetid.split_long_lines(c.text, cfg.max_line_chars) for c in da_cues]
        changed = sum(a != c.text for a, c in zip(split, da_cues, strict=True))
        da_cues = [replace(c, text=t) for c, t in zip(da_cues, split, strict=True)]
        speed_lines.append(f"Linjer over {cfg.max_line_chars} tegn delt i to: {changed} replikker")
    if char_budgets is not None:
        within = sum(1 for p in kept if char_budgets[p] is not None and laesetid.chars(res.da[p]) <= char_budgets[p])
        given = sum(b is not None for b in char_budgets)
        speed_lines.append(f"Tegnbudget: {given} af {len(en_cues)} replikker fik et loft, {within} holdt sig inden for")
    if "forlaeng" in extras:  # 9.12.2026: for hurtige replikker bliver stående længere (ind i pausen)
        speed_lines.append(f"Læsehastighed dansk før forlængelse: {laesetid.speed(da_cues).text()}")
        da_cues, extended = laesetid.extend(da_cues)
        speed_lines.append(f"Forlænget: {extended} replikker (højst {laesetid.MAX_EXTEND_MS / 1000:g} s)")
    speed_lines.append(f"Læsehastighed dansk: {laesetid.speed(da_cues).text()}")
    write_file_atomic(out, da_cues)  # ingen kreditlinje i testfilen
    elapsed = clock() - started

    # De skarpere flag vises altid i rapporten, så v3 og v4 kan sammenlignes på samme kontrol.
    flags = check_all(
        da_cues,
        EnglishIndex(en_cues),
        cfg.max_line_chars,
        cfg.bad_words(),
        wordlist,
        strict=True,
        reading_speed_max=cfg.reading_speed_max,
    )
    # Informationsflag (fx reading_speed) tælles for sig: de ville ikke blive sendt i rettelsesrunden.
    fix = fix_flags(flags)
    counts = Counter(f for fl in fix.values() for f in fl)
    info_counts = Counter(f for fl in flags.values() for f in fl if f in INFO_FLAGS)
    examples = [f"  #{p + 1} {', '.join(fl)}: {da_cues[p].text.replace(chr(10), ' / ')}" for p, fl in fix.items()]

    # --rettelse: driftens rettelsesrunde med samme model. Filen skrives igen med rettelserne.
    fix_lines: list[str] = []
    fix_cost: float | None = 0.0
    if fix_round and fix:
        from .direct import fix_flagged  # her, fordi direct.py selv henter fra dette modul

        used = {"inp": 0, "out": 0, "read": 0, "write": 0}

        def fix_usage(_model, inp, out, cache_read=0, cache_write=0, _factor=1.0):
            used["inp"] += inp
            used["out"] += out
            used["read"] += cache_read
            used["write"] += cache_write

        extra = "\n\n".join(x for x in (ctx_text, wordlist.block() if wordlist else "") if x)
        fix_started = clock()
        try:
            fixes = fix_flagged(
                da_cues,
                [en_cues[p].text for p in kept],
                fix,
                cfg,
                client,
                call_timeout,
                fix_usage,
                extra,
                provider=provider,
                model=model,
                effort=effort,
                keep_register="register" in extras,
            )
        except AccountBlocked as e:
            log.error("%s - rettelsesrunden blev ikke kørt", e.reason)
            fixes = {}
        fixed = [replace(c, text=fixes[p]) if fixes.get(p) else c for p, c in enumerate(da_cues)]
        write_file_atomic(out, fixed)
        after = fix_flags(
            check_all(
                fixed,
                EnglishIndex(en_cues),
                cfg.max_line_chars,
                cfg.bad_words(),
                wordlist,
                strict=True,
                reading_speed_max=cfg.reading_speed_max,
            )
        )
        fix_cost = model_price(model, used["inp"], used["out"], used["read"], used["write"], factor=price_factor)
        sent = min(len(fix), cfg.max_fix_lines)
        fix_lines = [
            f"Rettelsesrunde: {len(fixes)} af {sent} flagede replikker rettet, "
            + ("pris ukendt" if fix_cost is None else f"{fix_cost:.4f} USD")
            + f" (tokens ind {used['inp'] + used['read'] + used['write']}, ud {used['out']}), "
            + f"tid {_duration(clock() - fix_started)}",
            f"Rettelsesflag efter rettelsesrunden: {len(after)}",
            *[
                f"  #{p + 1} før: {da_cues[p].text.replace(chr(10), ' / ')}\n  #{p + 1} nu:  "
                + fixes[p].replace(chr(10), " / ")
                for p in sorted(fixes)[:10]
                if fixes[p]
            ],
        ]
    elif fix_round:
        fix_lines = ["Rettelsesrunde: ingen flagede replikker - ikke kørt"]
    elapsed = clock() - started

    inp, outp = res.input_tokens, res.output_tokens
    cost = model_price(model, inp, outp, res.cache_read, res.cache_write, factor=price_factor)
    glossary_batched = wordlist is not None and wordlist.batched
    if wordlist is not None and wordlist.cost is not None:
        wordlist.cost *= price_factor
    if wordlist is not None:
        inp, outp = inp + wordlist.input_tokens, outp + wordlist.output_tokens
        if not glossary_batched:  # en ordliste fra en batch står på sin egen linje, ikke under "Pris direkte"
            cost = None if cost is None or wordlist.cost is None else cost + wordlist.cost
    bs = res.batch
    batch_lines = []
    if bs is not None:
        batch_cost = model_price(
            model, bs.input_tokens, bs.output_tokens, bs.cache_read, bs.cache_write, factor=BATCH_FACTOR
        )
        direct_cost = cost
        cost = None if cost is None or batch_cost is None else cost + batch_cost
        inp, outp = inp + bs.input_tokens, outp + bs.output_tokens
        batch_lines = [
            f"Batch: {bs.sent} bidder {'hentet fra ' + batch_id if bs.reused else 'sendt'}, {bs.ok} lykkedes, "
            f"{bs.direct_after} oversat direkte bagefter, ventetid {_duration(bs.seconds)}"
            + (" (aflyst efter --batch-timeout)" if bs.canceled else ""),
            "Pris batch (50 %): "
            + ("pris ukendt" if batch_cost is None else f"{batch_cost:.4f} USD")
            + f" (tokens ind {bs.input_tokens + bs.cache_read + bs.cache_write}, ud {bs.output_tokens})"
            + (" - allerede betalt i den hentede batch" if bs.reused else ""),
            "Pris direkte: " + ("pris ukendt" if direct_cost is None else f"{direct_cost:.4f} USD"),
        ]
    if cost is not None and "cache1h" in extras and cache:  # 1-times cache-skrivning koster 2x inputpris, ikke 1,25x
        price_in = (MODEL_PRICES.get(model) or (0.0, 0.0))[0]
        writes = res.cache_write * price_factor + (bs.cache_write * BATCH_FACTOR if bs is not None else 0)
        extra_1h = writes * price_in * (2.0 - CACHE_WRITE_FACTOR) / 1_000_000
        cost += extra_1h
        batch_lines.append(f"Cache 1 time: skrivning regnet til 2x inputpris (+{extra_1h:.4f} USD i prisen)")
    if glossary_batched:
        cost = None if cost is None or wordlist.cost is None else cost + wordlist.cost
    if fix_lines and fix_cost:  # rettelsesrunden tæller med i den samlede pris
        cost = None if cost is None else cost + fix_cost
    cache_read = res.cache_read + (bs.cache_read if bs else 0)
    cache_write = res.cache_write + (bs.cache_write if bs else 0)
    tier_line = []
    flex_extra = 0.0
    if tier is not None and tier.standard_calls:  # kald på standardtakst koster fuld pris, ikke FLEX_FACTOR
        full = model_price(model, tier.standard_tokens[0], tier.standard_tokens[1], tier.standard_tokens[2])
        flex_extra = (full or 0.0) * (1 - price_factor)
        cost = None if cost is None else cost + flex_extra
    if tier is not None:
        tier_line = [
            f"Takst: {service_tier}"
            + (f" (prisen er regnet med {FLEX_FACTOR:.0%} af listeprisen)" if service_tier == "flex" else "")
            + f"; Google svarede: {tier.said()}"
        ]
        if tier.busy:
            tier_line.append(
                f"Flex-kø: {tier.busy} afvisninger (503), ventet {tier.waited:g} s i alt, "
                f"{tier.standard_calls} kald endte på standardtakst"
                + (f" (tillæg {flex_extra:.4f} USD er med i prisen)" if flex_extra else "")
            )
        if tier.mismatch():
            tier_line.append(
                f"OBS: Google brugte en anden takst end {service_tier} i mindst ét svar - prisen ovenfor passer ikke."
            )
    if not glossary:
        glossary_line = "Ordliste: slået fra"
    elif wordlist is None:
        glossary_line = "Ordliste: kunne ikke laves (se loggen)"
    else:
        price = "pris ukendt" if wordlist.cost is None else f"{wordlist.cost:.4f} USD"
        if glossary_batched:
            price += f" (i batch til halv pris, ventetid {_duration(wordlist.waited)})"
        glossary_line = f"Ordliste: {len(wordlist.terms)} termer, {len(wordlist.address)} tiltaler, {price}"
    report = "\n".join(
        [
            "Testrapport (oversaet-test)",
            *(_context_lines(ctx_text, wordlist) if show_context else []),
            f"Engelsk fil: {en_path}",
            en_kind,
            f"Resultat: {out}",
            f"Provider: {provider}",
            f"Model: {model} (effort {effort or '-'})",
            f"Kontakter: {switches}",
            "Filmkontekst: " + (f"{len(ctx_text)} tegn" if ctx_text else "ingen"),
            glossary_line,
            "HI-rensning: "
            + (hi_result.stats.text() if hi_clean else "slået fra")
            + (f" (talere: {', '.join(hi_result.speakers)})" if hi_result.speakers else ""),
            f"Replikker: {len(en_cues)}"
            + (f" (heraf {len(en_cues) - len(kept)} med kun fyldlyde fjernet)" if len(kept) < len(en_cues) else ""),
            f"Bidder: {res.batches} (kald i alt: {res.calls})",
            f"Tokens ind: {inp + cache_read + cache_write}"
            + (f" (heraf cache-læs {cache_read}, cache-skriv {cache_write})" if cache or cache_read else ""),
            f"Tokens ud: {outp}",
            *(
                [f"Tænkning: {res.thinking_calls} af {res.calls} direkte kald havde en tænkeblok"]
                if extras and provider == "anthropic"
                else []
            ),
            *(
                [f"Tænke-tokens: {res.think_tokens + (res.batch.think_tokens if res.batch else 0)} af {outp} tokens ud"]
                if provider != "anthropic" or res.think_tokens or (res.batch and res.batch.think_tokens)
                else []
            ),
            "Pris: " + ("pris ukendt" if cost is None else f"{cost:.4f} USD"),
            *tier_line,
            *batch_lines,
            f"Tid: {_duration(elapsed)}",
            f"Rettelsesflag fra kontrollen: {len(fix)}"
            + (" (" + ", ".join(f"{k}={v}" for k, v in counts.most_common()) + ")" if fix else ""),
            f"Informationsflag (sendes ikke til rettelse): {count_info(flags)}"
            + (" (" + ", ".join(f"{k}={v}" for k, v in info_counts.most_common()) + ")" if info_counts else ""),
            *(["Eksempler:", *examples[:10]] if examples else []),
            *speed_lines,
            *fix_lines,
            f"Faldt tilbage til engelsk: {len(fallback)}"
            + (f" (replik {_numbers([p + 1 for p in fallback])})" if fallback else ""),
            "Kreditlinje: ingen (testtilstand)",
        ]
    )
    print(report)
    return 0


def _context_lines(ctx_text: str | None, wordlist) -> list[str]:
    """--vis-kontekst: det, modellen fik ud over replikkerne (trin B4d)."""
    lines = ["--- Filmkontekst ---", ctx_text or "(ingen)", "--- Ordliste ---"]
    if wordlist is None:
        lines.append("(ingen)")
    else:
        lines.append(f"Termer ({len(wordlist.terms)}):")
        lines += [
            f'- "{t["en"]}" -> "{t["da"]}"' + (f" ({t['note']})" if t.get("note") else "") for t in wordlist.terms
        ]
        lines.append(f"Tiltaler ({len(wordlist.address)}):")
        lines += [f"- {a['who']} til {a['to']}: {a['form']}" for a in wordlist.address]
        if wordlist.tone:
            lines.append(f"Tone: {wordlist.tone}")
    return [*lines, "---"]


def _test_context(cfg: Config, tmdb_id: str | None, http) -> str | None:
    """Kontekst i testtilstanden: kun fra TMDB (--tmdb-id), uden Radarr-opslag."""
    from . import kontekst

    if not tmdb_id:
        log.warning("--context on uden --tmdb-id: oversætter uden kontekst")
        return None
    key = cfg.tmdb_key()
    if not key:
        log.warning("Ingen TMDB-nøgle i %s eller TMDB_API_KEY - oversætter uden kontekst", cfg.tmdb_api_key_file)
        return None
    if http is None:
        import httpx2

        http = httpx2.Client(timeout=httpx2.Timeout(60.0))
    return kontekst.for_tmdb_id(kontekst.Tmdb(cfg.tmdb_url, key, http), tmdb_id)


def count_formats(da_path: str, client, model: str = "claude-opus-5-5", out=print) -> int:
    """oversaet tael-format (8.12.2026): hvor mange tokens svaret fylder i tre formater (gratis: count_tokens).

    Bruger en færdig dansk fil som svaret: nuværende JSON-liste, JSON-objekt {"nr": "tekst"} og linjer "nr|tekst",
    plus den rene tekst. Viser, hvor meget indpakningen koster, før der bygges et nyt svarformat.
    """
    cues = read_file(da_path)
    texts = [c.text.replace("\n", "\\n") for c in cues]
    if not texts:
        out(f"{da_path} har ingen replikker")
        return 2
    forms = {
        "JSON-liste (i dag)": json.dumps(
            {"lines": [{"i": k, "da": t} for k, t in enumerate(texts, 1)]}, ensure_ascii=False, separators=(",", ":")
        ),
        'JSON-objekt {"nr":"tekst"}': json.dumps(
            {str(k): t for k, t in enumerate(texts, 1)}, ensure_ascii=False, separators=(",", ":")
        ),
        "linjer nr|tekst": "\n".join(f"{k}|{t}" for k, t in enumerate(texts, 1)),
        "kun teksten": "\n".join(texts),
    }

    def tokens(text: str) -> int:
        r = client.messages.count_tokens(model=model, messages=[{"role": "user", "content": text}])
        return int(getattr(r, "input_tokens", 0))

    base = tokens(".")
    counts = {name: max(0, tokens(text) - base) for name, text in forms.items()}
    first = counts["JSON-liste (i dag)"] or 1
    out(f"Fil: {da_path} ({len(texts)} replikker), talt med {model} (count_tokens er gratis)")
    for name, n in counts.items():
        out(f"  {name:28s} {n:7d} tokens  {n / len(texts):5.1f} pr. replik  {100 * n / first:5.1f} %")
    pure = counts["kun teksten"]
    out(f"Indpakningen i dag: {first - pure} tokens = {100 * (first - pure) / first:.0f} % af det synlige svar")
    return 0


def run_reading_time(da_path: str, out: str | None = None, out_print=print) -> int:
    """oversaet laesetid (9.12.2026): læsehastigheden i en dansk fil, og med --ud en kopi med forlænget visningstid.

    Gratis (ingen kald). Bruges til at forlænge allerede oversatte testfiler og til at se dem på tv.
    """
    try:
        cues = read_file(da_path)
    except OSError as e:
        log.error("Kan ikke læse %s (%s)", da_path, e.strerror or type(e).__name__)
        return 2
    if not cues:
        log.error("Der er ingen replikker i %s", da_path)
        return 2
    lines = [f"Fil: {da_path}", f"Læsehastighed: {laesetid.speed(cues).text()}"]
    if out:
        if os.path.abspath(out) == os.path.abspath(da_path):
            log.error("--ud må ikke være den samme fil som --da")
            return 2
        if os.path.exists(out):
            log.error("%s findes allerede - vælg et nyt filnavn", out)
            return 2
        longer, extended = laesetid.extend(cues)
        write_file_atomic(out, longer)
        lines += [
            f"Forlænget: {extended} replikker (højst {laesetid.MAX_EXTEND_MS / 1000:g} s, starttider uændrede)",
            f"Læsehastighed efter: {laesetid.speed(longer).text()}",
            f"Skrevet: {out}",
        ]
    out_print("\n".join(lines))
    return 0

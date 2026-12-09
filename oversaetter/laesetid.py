"""Læsetid (9.12.2026, kun testtilstanden indtil videre): længere visningstid og tegnbudget pr. replik.

Jesper 9.12.2026: teksterne er hurtige at læse (28-53 % af replikkerne over 17 tegn/sek. på testafsnittene), fordi
den engelske kilde er næsten ordret tale, og den danske tekst er lige så lang. To værktøjer, der testes hver for sig
og sammen:

- forlæng: en for hurtig replik bliver stående længere, ind i pausen før den næste replik - højst MAX_EXTEND_MS,
  aldrig tættere end GAP_MS på den næste og aldrig længere end MAX_DURATION_MS i alt. Ingen ord forsvinder.
  Starttidspunktet flyttes aldrig (en tekst før talen afslører replikken).
- tegnbudget: replikker, der stadig er for hurtige efter en forlængelse, får et loft over antal tegn med til
  modellen ("max"), så den kun forkorter dem. Loftet er aldrig under MIN_KEEP af den engelske længde.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from .checks import plain
from .srt import Cue

TARGET_CPS = 17.0  # Jesper 9.12.2026: start med 17 tegn/sek. (Netflix' grænse for voksne)
MAX_EXTEND_MS = 1000  # forlængelse ud over 1 s hjalp næsten ikke i simuleringen 9.12.2026
GAP_MS = 83  # 2 billeder ved 24 fps mellem to tekster
MAX_DURATION_MS = 7000
MIN_KEEP = 0.6  # tegnbudgettet beder aldrig om at skære mere end 40 % væk


def chars(text: str) -> int:
    """Tegn på skærmen: uden koder og tags, linjeskift tæller som mellemrum (samme regel som kontrollen)."""
    return len(plain(text).replace("\n", " ").strip())


def _room(cues: list[Cue], i: int, max_extend_ms: int) -> int:
    """Hvor mange ms replik i højst kan blive stående længere."""
    cue = cues[i]
    nxt = cues[i + 1].start if i + 1 < len(cues) else cue.end + max_extend_ms + GAP_MS
    return max(0, min(max_extend_ms, nxt - GAP_MS - cue.end, MAX_DURATION_MS - (cue.end - cue.start)))


def extend(cues: list[Cue], cps: float = TARGET_CPS, max_extend_ms: int = MAX_EXTEND_MS) -> tuple[list[Cue], int]:
    """Forlæng for hurtige replikker ind i pausen efter dem. Giver (nye replikker, antal forlængede)."""
    out = [replace(c) for c in cues]
    changed = 0
    for i, cue in enumerate(out):
        need = math.ceil(chars(cue.text) / cps * 1000) - (cue.end - cue.start)
        if need <= 0:
            continue
        add = min(need, _room(out, i, max_extend_ms))
        if add > 0:
            out[i] = replace(cue, end=cue.end + add)
            changed += 1
    return out, changed


def budgets(cues: list[Cue], cps: float = TARGET_CPS, with_extend: bool = True) -> list[int | None]:
    """Tegnbudget pr. engelsk replik: None, når replikken kan nå at blive læst (evt. med forlængelse).

    Den danske tekst er typisk lige så lang som den engelske, så en replik får et budget, når den engelske tekst er
    for lang til den tid, den kan stå på skærmen.
    """
    out: list[int | None] = []
    for i, cue in enumerate(cues):
        n = chars(cue.text)
        shown = (cue.end - cue.start) + (_room(cues, i, MAX_EXTEND_MS) if with_extend else 0)
        limit = math.floor(max(shown, 0) / 1000 * cps)
        out.append(None if n <= limit else max(limit, math.ceil(n * MIN_KEEP)))
    return out


@dataclass
class Speed:
    cues: int
    total_chars: int
    over_17: float  # andel over TARGET_CPS
    over_20: float

    def text(self) -> str:
        return (
            f"{self.total_chars} tegn, {self.over_17:.0%} af replikkerne over {TARGET_CPS:g} tegn/sek., "
            f"{self.over_20:.0%} over 20"
        )


def speed(cues: list[Cue], cps: float = TARGET_CPS) -> Speed:
    """Læsehastighed: replikker under 0,3 s tælles ikke med (fx "Ja." på et klip)."""
    rates = [chars(c.text) / ((c.end - c.start) / 1000) for c in cues if c.end - c.start >= 300]
    total = sum(chars(c.text) for c in cues)
    if not rates:
        return Speed(len(cues), total, 0.0, 0.0)
    return Speed(len(cues), total, sum(r > cps for r in rates) / len(rates), sum(r > 20 for r in rates) / len(rates))

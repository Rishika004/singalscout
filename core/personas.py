"""Persona map (§6 stage 4): which persona a job title belongs to, and coverage.

A title matches a persona when it contains one of the persona's title keywords (as whole
words) and, if the persona lists seniorities, the title's seniority is one of them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

# Seniority words we recognise in titles, most senior first. Values match the persona
# config (§15) and Apollo's person_seniorities.
SENIORITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(p, re.IGNORECASE)) for name, p in (
        ("founder", r"\b(co-?)?founder\b"),
        ("c_suite", r"\b(chief\b|c[a-z]{1,2}o\b|president\b)"),
        ("vp", r"\b(s?vp|evp|vice[\s-]president)\b"),
        ("head", r"\bhead\b"),
        ("director", r"\bdirector\b"),
        ("manager", r"\b(manager|lead)\b"),
        ("senior", r"\b(senior|sr\.?|principal|staff)\b"),
    )
)
# "president" must not fire on "vice president"
_VICE = re.compile(r"vice[\s-]president", re.IGNORECASE)


def seniority_of(title: str | None) -> str | None:
    if not title:
        return None
    for name, rx in SENIORITY_PATTERNS:
        if name == "c_suite" and _VICE.search(title) and not re.search(r"\bchief\b", title, re.I):
            continue
        if rx.search(title):
            return name
    return None


@dataclass(frozen=True)
class PersonaSpec:
    id: str
    name: str
    title_keywords: tuple[str, ...]
    seniority: tuple[str, ...] = ()

    @classmethod
    def of(cls, id: str, name: str, title_keywords: Iterable[str],
           seniority: Iterable[str] = ()) -> PersonaSpec:
        return cls(id, name, tuple(k.strip().lower() for k in title_keywords if k.strip()),
                   tuple(s.strip().lower().replace("-", "_") for s in seniority if s.strip()))


def _keyword_hits(title: str, keywords: Sequence[str]) -> int:
    t = title.lower()
    return sum(1 for k in keywords if re.search(rf"(?<![a-z]){re.escape(k)}(?![a-z])", t))


def matches(title: str | None, persona: PersonaSpec) -> bool:
    if not title or not persona.title_keywords:
        return False
    if not _keyword_hits(title, persona.title_keywords):
        return False
    if persona.seniority:
        return seniority_of(title) in persona.seniority
    return True


def best_persona(title: str | None, personas: Sequence[PersonaSpec]) -> PersonaSpec | None:
    """The matching persona with the most keyword hits (ties: first listed)."""
    best, hits = None, 0
    for p in personas:
        if matches(title, p):
            h = _keyword_hits(title or "", p.title_keywords)
            if h > hits:
                best, hits = p, h
    return best


@dataclass
class Coverage:
    persona: PersonaSpec
    contact_ids: list[str] = field(default_factory=list)

    @property
    def covered(self) -> bool:
        return bool(self.contact_ids)


def coverage(personas: Sequence[PersonaSpec],
             contacts: Iterable[tuple[str, str | None]]) -> list[Coverage]:
    """contacts: (contact_id, persona_id). One Coverage per persona, in persona order."""
    cov = {p.id: Coverage(p) for p in personas}
    for cid, pid in contacts:
        if pid in cov:
            cov[pid].contact_ids.append(cid)
    return list(cov.values())

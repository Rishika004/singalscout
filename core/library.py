"""A workspace's signal library: which technologies to look for, how much they count,
and the fingerprints to find them (built-in patterns merged with custom ones)."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from core.score import Definition
from core.signatures import CompiledSignature, Signature, builtin, compile_signature

log = logging.getLogger("signalscout.library")


@dataclass(frozen=True)
class LibraryEntry:
    technology: str
    category: str
    kind: str
    weight: int
    patterns: dict[str, Any]


def build_signatures(entries: Iterable[LibraryEntry]) -> list[CompiledSignature]:
    """One compiled signature per technology in the library (deduped across kinds)."""
    by_tech: dict[str, Signature] = {}
    for e in entries:
        key = e.technology.strip().lower()
        custom = Signature.from_patterns(e.technology, e.category, e.patterns or {})
        base = builtin(e.technology)
        sig = base.merged(custom) if base else custom
        if key in by_tech:
            sig = by_tech[key].merged(sig)
        by_tech[key] = sig
    out = []
    for sig in by_tech.values():
        if sig.is_empty:
            log.warning("signal %r has no built-in or custom patterns; skipped", sig.technology)
            continue
        out.append(compile_signature(sig))
    return out


def definitions(entries: Iterable[LibraryEntry]) -> list[Definition]:
    return [Definition(e.technology, e.kind, e.weight) for e in entries]


# §15 config example, used to seed a fresh workspace.
DEFAULT_LIBRARY: tuple[LibraryEntry, ...] = (
    LibraryEntry("HubSpot", "CRM / Marketing automation", "target", 30, {}),
    LibraryEntry("Intercom", "Live chat", "target", 15, {}),
    LibraryEntry("Google Tag Manager", "Tag manager", "target", 5, {}),
    LibraryEntry("HubSpot", "CRM / Marketing automation", "integrates_with", 0, {}),
    LibraryEntry("Salesforce", "CRM", "integrates_with", 0, {}),
    LibraryEntry("Salesforce", "CRM", "disqualify", 0, {}),
)
DEFAULT_ICP = {
    "firmographics": {"employees": [20, 500], "countries": ["IN", "US", "GB"], "fit_points": 10},
    "integration_bonus": 10,
    "disqualify_penalty": 100,
    "new_signal_bonus": 20,
    "rescan_days": 7,
}
DEFAULT_PERSONAS = (
    {"name": "Marketing lead", "title_keywords": ["marketing", "growth", "demand gen"],
     "seniority": ["head", "director", "vp"], "departments": ["marketing"]},
    {"name": "RevOps", "title_keywords": ["revops", "revenue operations", "sales ops", "crm"],
     "seniority": [], "departments": ["operations", "sales"]},
)

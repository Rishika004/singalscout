"""Where inside a stored evidence string the signature matched, so the UI can highlight
the exact text that proves a signal."""

from __future__ import annotations

from collections.abc import Iterable

from core.signatures import CompiledSignature, catalog, compile_signature


def _patterns(sig: CompiledSignature):
    yield from sig.html
    yield from (rx for _, rx in sig.headers)
    yield from sig.cookies
    yield from sig.dns_mx
    yield from sig.dns_txt


def match_span(sig: CompiledSignature | None, evidence: str) -> tuple[int, int] | None:
    """Longest regex match of the signature inside the evidence, or None."""
    if sig is None or not evidence:
        return None
    best: tuple[int, int] | None = None
    for rx in _patterns(sig):
        m = rx.search(evidence)
        if m and m.end() > m.start() and (best is None or m.end() - m.start() > best[1] - best[0]):
            best = (m.start(), m.end())
    return best


class SpanFinder:
    """Library signatures first, then the built-in catalog (for signals of technologies
    that have since left the library)."""

    def __init__(self, library: Iterable[CompiledSignature]):
        self._by_tech = {s.technology.lower(): s for s in library}
        self._catalog: dict[str, CompiledSignature] | None = None

    def __call__(self, technology: str, evidence: str) -> tuple[int, int] | None:
        sig = self._by_tech.get(technology.lower())
        span = match_span(sig, evidence)
        if span is None:
            if self._catalog is None:
                self._catalog = {s.technology.lower(): compile_signature(s) for s in catalog()}
            span = match_span(self._catalog.get(technology.lower()), evidence)
        return span

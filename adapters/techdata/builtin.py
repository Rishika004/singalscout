"""Default, free tech-data provider: the built-in detector (§5.1)."""

from __future__ import annotations

from collections.abc import Iterable

from adapters.base import EvidencedSignal, TechDataProvider
from adapters.registry import register
from core.detect import detect
from core.signatures import CompiledSignature, catalog, compile_signature


@register("techdata", "builtin")
class BuiltinDetector(TechDataProvider):
    def __init__(self, signatures: Iterable[CompiledSignature] | None = None, **detect_kwargs):
        self.signatures = list(signatures or (compile_signature(s) for s in catalog()))
        self.detect_kwargs = detect_kwargs

    async def detect(self, domain: str) -> list[EvidencedSignal]:
        result = await detect(domain, self.signatures, **self.detect_kwargs)
        return result.signals

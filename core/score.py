"""Transparent account scoring (§6 stage 2, §1 goal 9).

score = Σ weight(target tech found)
      + integration_bonus      (once, if any integrates_with tech is found)
      − disqualify_penalty     (once, if any disqualify tech is found)
      + new_signal_bonus       (once, if a library tech appeared since the last scan)
      + fit_points per matching firmographic (employees range, country, industry)

Every term that applies, or was checked and did not, comes back as a reason.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

DEFAULT_FIT_POINTS = 10


@dataclass(frozen=True)
class Definition:
    technology: str
    kind: str  # target | integrates_with | disqualify
    weight: int = 0


@dataclass
class Icp:
    integration_bonus: int = 10
    disqualify_penalty: int = 100
    new_signal_bonus: int = 20
    firmographics: dict[str, Any] = field(default_factory=dict)

    @property
    def fit_points(self) -> int:
        return int(self.firmographics.get("fit_points", DEFAULT_FIT_POINTS))


@dataclass(frozen=True)
class Firmographics:
    employees: int | None = None
    country: str | None = None
    industry: str | None = None


@dataclass(frozen=True)
class FoundSignal:
    technology: str
    evidence: str = ""
    source: str = ""
    is_new: bool = False


@dataclass
class Reason:
    kind: str  # target | integration | disqualify | new_signal | firmographic
    label: str
    points: int
    technology: str | None = None
    evidence: str | None = None
    source: str | None = None


@dataclass
class ScoreResult:
    score: int
    reasons: list[Reason]

    def reasons_json(self) -> list[dict[str, Any]]:
        return [asdict(r) for r in self.reasons]


def _norm(s: str) -> str:
    return s.strip().lower()


def score_account(definitions: Iterable[Definition], found: Iterable[FoundSignal], icp: Icp,
                  firmo: Firmographics | None = None) -> ScoreResult:
    defs = list(definitions)
    by_tech = {_norm(f.technology): f for f in found}
    firmo = firmo or Firmographics()
    reasons: list[Reason] = []

    def hit(tech: str) -> FoundSignal | None:
        return by_tech.get(_norm(tech))

    for d in (d for d in defs if d.kind == "target"):
        f = hit(d.technology)
        if f:
            reasons.append(Reason("target", f"Uses {d.technology}", d.weight, d.technology,
                                  f.evidence, f.source))

    integ = [hit(d.technology) for d in defs if d.kind == "integrates_with"]
    integ = [f for f in integ if f]
    if integ:
        names = ", ".join(sorted({f.technology for f in integ}))
        reasons.append(Reason("integration", f"Runs a tool we integrate with ({names})",
                              icp.integration_bonus, integ[0].technology, integ[0].evidence,
                              integ[0].source))

    disq = [hit(d.technology) for d in defs if d.kind == "disqualify"]
    disq = [f for f in disq if f]
    if disq:
        names = ", ".join(sorted({f.technology for f in disq}))
        reasons.append(Reason("disqualify", f"Disqualified: uses {names}",
                              -icp.disqualify_penalty, disq[0].technology, disq[0].evidence,
                              disq[0].source))

    library = {_norm(d.technology) for d in defs if d.kind != "disqualify"}
    new = [f for t, f in by_tech.items() if f.is_new and t in library]
    if new:
        names = ", ".join(sorted({f.technology for f in new}))
        reasons.append(Reason("new_signal", f"Just rolled out: {names}", icp.new_signal_bonus,
                              new[0].technology, new[0].evidence, new[0].source))

    reasons += _firmographic_reasons(icp, firmo)
    return ScoreResult(sum(r.points for r in reasons), reasons)


def _firmographic_reasons(icp: Icp, firmo: Firmographics) -> list[Reason]:
    fg, pts, out = icp.firmographics, icp.fit_points, []
    rng = fg.get("employees")
    if rng:
        lo, hi = rng
        if firmo.employees is None:
            out.append(Reason("firmographic", "Employee count unknown", 0))
        elif lo <= firmo.employees <= hi:
            out.append(Reason("firmographic", f"{firmo.employees} employees (in {lo}–{hi})", pts))
        else:
            out.append(Reason("firmographic",
                              f"{firmo.employees} employees (outside {lo}–{hi})", 0))
    for key, value, label in (("countries", firmo.country, "Country"),
                              ("industries", firmo.industry, "Industry")):
        allowed = fg.get(key)
        if not allowed:
            continue
        if not value:
            out.append(Reason("firmographic", f"{label} unknown", 0))
        elif _norm(value) in {_norm(a) for a in allowed}:
            out.append(Reason("firmographic", f"{label} {value} is in ICP", pts))
        else:
            out.append(Reason("firmographic", f"{label} {value} is outside ICP", 0))
    return out


def formula_text(definitions: Iterable[Definition], icp: Icp) -> str:
    """Human-readable formula for the ICP page's live preview."""
    defs = list(definitions)
    parts = [f"{d.weight}×[{d.technology}]" for d in defs if d.kind == "target"]
    integ = sorted({d.technology for d in defs if d.kind == "integrates_with"})
    disq = sorted({d.technology for d in defs if d.kind == "disqualify"})
    s = " + ".join(parts) or "0"
    if integ:
        s += f" + {icp.integration_bonus}×[any of {', '.join(integ)}]"
    if disq:
        s += f" − {icp.disqualify_penalty}×[any of {', '.join(disq)}]"
    s += f" + {icp.new_signal_bonus}×[new signal]"
    fg = icp.firmographics
    fits = [k for k in ("employees", "countries", "industries") if fg.get(k)]
    if fits:
        s += f" + {icp.fit_points}×[each fit: {', '.join(fits)}]"
    return s

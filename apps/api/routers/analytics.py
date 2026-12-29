"""Dashboard numbers (§9 `GET /api/analytics/summary`)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Date, and_, cast, func, select
from sqlalchemy.orm import Session

from apps.api.db import get_session
from apps.api.deps import current_org
from apps.api.models import tables as m
from apps.api.routers.accounts import _summary
from apps.api.schemas.core import DayCount, FunnelStep, Kpis, SummaryOut, TechCount
from apps.api.services.integrations import get_integration
from core.pipeline import load_library

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

HOT_THRESHOLD = 30  # score at which an account counts as "hot" on the dashboard


def _current():
    """Signal rows still present in the company's latest scan."""
    return and_(m.Signal.company_id == m.Company.id,
                m.Signal.last_seen_at >= m.Company.last_scanned_at)


@router.get("/summary", response_model=SummaryOut)
def summary(days: int = Query(30, ge=1, le=365), org: m.Org = Depends(current_org),
            session: Session = Depends(get_session)) -> SummaryOut:
    org_co = m.Company.org_id == org.id

    def count(stmt) -> int:
        return session.scalar(stmt) or 0

    accounts = count(select(func.count()).select_from(m.Company).where(org_co))
    scanned = count(select(func.count()).select_from(m.Company)
                    .where(org_co, m.Company.last_scanned_at.is_not(None)))
    with_signals = count(select(func.count(func.distinct(m.Company.id)))
                         .select_from(m.Company).join(m.Signal, _current()).where(org_co))
    new_signals = count(select(func.count()).select_from(m.Company).join(m.Signal, _current())
                        .where(org_co, m.Signal.is_new.is_(True)))
    in_crm = count(select(func.count()).select_from(m.Company)
                   .where(org_co, m.Company.crm_id.is_not(None)))
    hot = count(select(func.count()).select_from(m.Company)
                .where(org_co, m.Company.score >= HOT_THRESHOLD))
    avg = session.scalar(select(func.avg(m.Company.score)).where(
        org_co, m.Company.last_scanned_at.is_not(None)))
    jobs = dict(session.execute(select(m.Job.status, func.count()).where(
        m.Job.org_id == org.id, m.Job.status.in_(["queued", "running", "failed"]))
        .group_by(m.Job.status)).all())

    # signals first seen per day (new = appeared on a rescan), zero-filled
    start = datetime.now(UTC).date() - timedelta(days=days - 1)
    day = cast(m.Signal.first_seen_at, Date)
    rows = session.execute(
        select(day, func.count(), func.count().filter(m.Signal.is_new.is_(True)))
        .join(m.Company, m.Company.id == m.Signal.company_id)
        .where(org_co, m.Signal.first_seen_at >= datetime.combine(start, datetime.min.time(),
                                                                 tzinfo=UTC))
        .group_by(day)).all()
    by_day: dict[date, tuple[int, int]] = {d: (n, new) for d, n, new in rows}
    series = [DayCount(day=(start + timedelta(days=i)).isoformat(),
                       signals=by_day.get(start + timedelta(days=i), (0, 0))[0],
                       new=by_day.get(start + timedelta(days=i), (0, 0))[1])
              for i in range(days)]

    rank = {"target": 0, "disqualify": 1, "integrates_with": 2}
    kinds: dict[str, str] = {}
    for e in sorted(load_library(session, org.id), key=lambda e: rank.get(str(e.kind), 9)):
        kinds.setdefault(e.technology.lower(), str(e.kind))
    tech_rows = session.execute(
        select(m.Signal.technology, func.count(func.distinct(m.Company.id)))
        .join(m.Company, _current()).where(org_co)
        .group_by(m.Signal.technology).order_by(func.count(func.distinct(m.Company.id)).desc(),
                                                m.Signal.technology).limit(10)).all()
    top = [TechCount(technology=t, kind=kinds.get(t.lower()), accounts=n) for t, n in tech_rows]

    hot_rows = session.scalars(select(m.Company).where(org_co, m.Company.score.is_not(None))
                               .order_by(m.Company.score.desc(), m.Company.domain).limit(6))
    crm = get_integration(session, org.id, "crm")
    return SummaryOut(
        kpis=Kpis(accounts=accounts, scanned=scanned, with_signals=with_signals,
                  new_signals=new_signals, in_crm=in_crm,
                  avg_score=round(float(avg), 1) if avg is not None else None,
                  jobs_running=jobs.get("queued", 0) + jobs.get("running", 0),
                  jobs_failed=jobs.get("failed", 0)),
        signals_by_day=series, top_technologies=top,
        funnel=[FunnelStep(stage="Scanned", count=scanned),
                FunnelStep(stage="With signals", count=with_signals),
                FunnelStep(stage=f"Score {HOT_THRESHOLD}+", count=hot),
                FunnelStep(stage="In CRM", count=in_crm)],
        hot_accounts=[_summary(session, c) for c in hot_rows],
        crm_provider=crm.provider if crm else "local", hot_threshold=HOT_THRESHOLD,
    )

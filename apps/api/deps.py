from __future__ import annotations

from fastapi import Depends
from sqlalchemy.orm import Session

from apps.api.db import get_session
from apps.api.models import tables as m
from core.pipeline import ensure_default_org


def current_org(session: Session = Depends(get_session)) -> m.Org:
    """Single-workspace dev mode: every request acts on the default org."""
    return ensure_default_org(session)

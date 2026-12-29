from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text

from apps.api.models import Base

ROOT = Path(__file__).resolve().parents[1]

SPEC_TABLES = {
    "orgs", "users", "integrations", "signal_definitions", "icp_settings", "personas",
    "companies", "signals", "scan_snapshots", "contacts", "facts", "workflows", "sequences",
    "sequence_steps", "activities", "meetings", "jobs", "suppression_list", "audit_log",
}
# M6: sender, offer and approval mode per workspace; M7: sending mailboxes and replies
EXTRA_TABLES = {"outreach_settings", "mailboxes", "replies"}


def test_metadata_matches_design_doc_tables():
    assert set(Base.metadata.tables) == SPEC_TABLES | EXTRA_TABLES


def test_key_constraints():
    t = Base.metadata.tables
    # one company per domain per org; one job per idempotency key
    assert any({c.name for c in u.columns} == {"org_id", "domain"}
               for u in t["companies"].constraints if u.__class__.__name__ == "UniqueConstraint")
    assert t["jobs"].c.idempotency_key.unique
    # evidence-first: signals and facts cannot be stored without proof
    assert not t["signals"].c.evidence.nullable and not t["signals"].c.source.nullable
    assert not t["facts"].c.source_url.nullable and not t["facts"].c.snippet.nullable
    assert t["facts"].c.embedding.type.dim == 1536


TEST_DB = os.environ.get("SIGNALSCOUT_TEST_DATABASE_URL")


@pytest.mark.integration
@pytest.mark.skipif(not TEST_DB, reason="SIGNALSCOUT_TEST_DATABASE_URL not set")
def test_migrations_apply_on_real_postgres():
    env = {**os.environ, "ALEMBIC_DATABASE_URL": TEST_DB}
    alembic = [sys.executable, "-m", "alembic"]
    for args in (["upgrade", "head"], ["downgrade", "base"], ["upgrade", "head"], ["check"]):
        subprocess.run(alembic + args, cwd=ROOT, env=env, check=True)
    engine = create_engine(TEST_DB)
    assert set(inspect(engine).get_table_names()) >= SPEC_TABLES
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1 FROM pg_extension WHERE extname='vector'")).scalar()

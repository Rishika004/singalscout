"""SignalScout CLI.

  python -m core.cli detect stripe.com razorpay.com [--all-signatures] [--json]
      Live detection only; prints signals + evidence; stores nothing.
  python -m core.cli scan acme.com ... | --file domains.txt [--force] [--queue]
      Full detect -> score pipeline into Postgres (inline, or --queue to the workers).
  python -m core.cli accounts [--min-score N] [--tech HubSpot]
      Ranked accounts with signals.
  python -m core.cli why acme.com
      Score breakdown with evidence for one account.
  python -m core.cli connect-hubspot
      Store a HubSpot access token (from HUBSPOT_ACCESS_TOKEN, else a hidden prompt),
      create the technographic_* properties; scans then sync to HubSpot.
  python -m core.cli connect-provider apollo|pdl|zerobounce|neverbounce
      Store a provider key from APOLLO_API_KEY / PDL_API_KEY / ZEROBOUNCE_API_KEY /
      NEVERBOUNCE_API_KEY (else a hidden prompt). Apollo/PDL keys are checked for free.
  python -m core.cli contacts acme.com [--no-providers]
      Stage 4 now: persona coverage, fill gaps (spends credits up to the cap), verify.
  python -m core.cli sync acme.com ... | --all
      Push current signals to the CRM now (HubSpot if connected, else local).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.detect import InvalidDomain, detect, validate_domain
from core.signatures import catalog, compile_signature


def _domains(args: argparse.Namespace) -> list[str]:
    items = list(args.domains or [])
    if getattr(args, "file", None):
        for line in Path(args.file).read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip().split(",")[0].strip()
            if line and line.lower() != "domain":
                items.append(line)
    if not items:
        sys.exit("no domains given")
    return items


def cmd_detect(args: argparse.Namespace) -> int:
    if args.all_signatures:
        sigs = [compile_signature(s) for s in catalog()]
    else:
        from apps.api.db import session_scope
        from core.library import build_signatures
        from core.pipeline import ensure_default_org, load_library

        with session_scope() as session:
            sigs = build_signatures(load_library(session, ensure_default_org(session).id))

    async def run_all():
        sem = asyncio.Semaphore(4)

        async def one(d):
            async with sem:
                try:
                    return await detect(d, sigs)
                except InvalidDomain as exc:
                    return exc

        return await asyncio.gather(*(one(d) for d in _domains(args)))

    results = asyncio.run(run_all())
    if args.json:
        print(json.dumps([
            {"error": str(r)} if isinstance(r, Exception) else
            {"domain": r.domain, "signals": [s.__dict__ for s in r.signals],
             "pages": [(p.url, p.status_code) for p in r.pages], "errors": r.errors}
            for r in results], indent=2))
        return 0
    for r in results:
        if isinstance(r, Exception):
            print(f"\n✗ {r}")
            continue
        pages = ", ".join(f"{p.status_code or 'ERR'}" for p in r.pages)
        print(f"\n■ {r.domain}  pages[{pages}]"
              + (f"  robots-blocked {len(r.robots_blocked)}" if r.robots_blocked else ""))
        for s in r.signals:
            print(f"    {s.technology:22} {s.evidence[:70]:70}  ← {s.source}")
        if not r.signals:
            print("    (no library signals found)")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    from apps.api.db import session_scope
    from core.pipeline import (
        crm_sync_job_for,
        detect_job_key,
        ensure_default_org,
        get_or_create_job,
        run_crm_sync_job,
        run_detect_job,
        run_score_job,
        score_job_for,
    )

    domains = []
    for d in _domains(args):
        try:
            domains.append(validate_domain(d))
        except InvalidDomain as exc:
            print(f"✗ {exc}")
    domains = list(dict.fromkeys(domains))

    if args.queue:
        from apps.api.services.queue import request_scans

        with session_scope() as session:
            org = ensure_default_org(session)
            for item in request_scans(session, org, domains, force=args.force):
                print(f"queued {item.domain:30} job {item.job_id} ({item.status})")
        return 0

    def one(domain: str) -> str:
        with session_scope() as session:
            org = ensure_default_org(session)
            job, _ = get_or_create_job(session, org.id, detect_job_key(org.id, domain,
                                       force=args.force), "detect",
                                       {"domain": domain, "force": args.force})
            try:
                job = run_detect_job(session, job.id)
            except Exception as exc:
                return f"✗ {domain:28} failed: {str(exc)[:120]}"
            if job.status == "skipped":
                return f"- {domain:28} skipped: {job.result_json.get('reason')}"
            sjob, _ = score_job_for(session, job)
            sjob = run_score_job(session, sjob.id)
            techs = [s["technology"] for s in job.result_json.get("signals", [])]
            crm = ""
            if not args.no_crm:
                cjob, _ = crm_sync_job_for(session, sjob)
                try:
                    cjob = run_crm_sync_job(session, cjob.id)
                    crm = f"  crm: {cjob.result_json.get('provider')} {cjob.status}"
                except Exception as exc:
                    crm = f"  crm: failed ({str(exc)[:80]})"
            return (f"✓ {domain:28} score {sjob.result_json['score']:>4}  "
                    f"{len(techs)} signals: {', '.join(techs) or '-'}{crm}")

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for line in pool.map(one, domains):
            print(line, flush=True)
    return 0


def cmd_accounts(args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from apps.api.db import session_scope
    from apps.api.models import tables as m
    from core.pipeline import current_signals, ensure_default_org

    with session_scope() as session:
        org = ensure_default_org(session)
        stmt = select(m.Company).where(m.Company.org_id == org.id)
        if args.min_score is not None:
            stmt = stmt.where(m.Company.score >= args.min_score)
        rows = session.scalars(stmt.order_by(m.Company.score.desc().nulls_last()))
        print(f"{'score':>6}  {'domain':28} signals")
        for c in rows:
            techs = [s.technology + ("*" if s.is_new else "") for s in current_signals(session, c)]
            if args.tech and args.tech.lower() not in {t.rstrip('*').lower() for t in techs}:
                continue
            score = "-" if c.score is None else f"{c.score:.0f}"
            print(f"{score:>6}  {c.domain:28} {', '.join(techs) or '-'}")
    print("(* = new since previous scan)")
    return 0


def cmd_why(args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from apps.api.db import session_scope
    from apps.api.models import tables as m
    from core.pipeline import ensure_default_org

    domain = validate_domain(args.domain)
    with session_scope() as session:
        org = ensure_default_org(session)
        c = session.scalars(select(m.Company).where(m.Company.org_id == org.id,
                                                    m.Company.domain == domain)).first()
        if c is None:
            sys.exit(f"{domain} has not been scanned")
        print(f"{domain}: score {c.score}")
        for r in c.score_reasons_json or []:
            line = f"  {r['points']:+5}  {r['label']}"
            if r.get("evidence"):
                line += f"\n         evidence: {r['evidence'][:90]}  ← {r['source']}"
            print(line)
    return 0


def cmd_connect_hubspot(args: argparse.Namespace) -> int:
    import getpass
    import os

    from adapters.crm.hubspot import HubSpotError
    from apps.api.db import session_scope
    from apps.api.services.integrations import connect_hubspot, public_config
    from core.pipeline import ensure_default_org

    token = (os.environ.get("HUBSPOT_ACCESS_TOKEN")
             or os.environ.get("HUBSPOT_PRIVATE_APP_TOKEN") or "").strip()
    if not token:
        token = getpass.getpass("HubSpot access token (input hidden): ").strip()
    with session_scope() as session:
        org = ensure_default_org(session)
        try:
            row = connect_hubspot(session, org, token)
        except HubSpotError as exc:
            print(f"✗ HubSpot rejected the connection: {exc}")
            return 1
        cfg = public_config(row)
    print(f"✓ connected HubSpot portal {cfg.get('portal_id')} ({cfg.get('ui_domain')}); "
          "created/verified the SignalScout property group and technographic_* properties."
          " The token is stored encrypted in Postgres.")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from apps.api.db import session_scope
    from apps.api.models import tables as m
    from core.pipeline import ensure_default_org, manual_crm_sync_job, run_crm_sync_job

    with session_scope() as session:
        org = ensure_default_org(session)
        stmt = select(m.Company).where(m.Company.org_id == org.id,
                                       m.Company.last_scanned_at.is_not(None))
        if not args.all:
            stmt = stmt.where(m.Company.domain.in_([validate_domain(d) for d in _domains(args)]))
        for c in list(session.scalars(stmt.order_by(m.Company.domain))):
            job, _ = manual_crm_sync_job(session, c)
            try:
                job = run_crm_sync_job(session, job.id)
            except Exception as exc:
                print(f"✗ {c.domain:28} {str(exc)[:150]}")
                continue
            r = job.result_json
            note = " +note" if r.get("note_id") else ""
            where = r.get("record_url") or r.get("reason") or ""
            print(f"{'✓' if job.status == 'succeeded' else '-'} {c.domain:28} "
                  f"{r.get('provider')} {job.status}{note}  {where}")
    return 0


def cmd_connect_provider(args: argparse.Namespace) -> int:
    import getpass
    import os

    from adapters.http import ProviderError
    from apps.api.db import session_scope
    from apps.api.services.integrations import KEY_ENV, PROVIDER_LABELS, connect_provider
    from core.pipeline import ensure_default_org

    label = PROVIDER_LABELS[args.provider]
    key = os.environ.get(KEY_ENV[args.provider], "").strip() or getpass.getpass(
        f"{label} API key (input hidden): ").strip()
    with session_scope() as session:
        org = ensure_default_org(session)
        try:
            row = connect_provider(session, org, args.provider, key)
        except ProviderError as exc:
            print(f"✗ {label} rejected the key: {exc}")
            return 1
        checked = "checked (no credits used)" if (row and args.provider in ("apollo", "pdl")) \
            else "saved (it is checked on first use)"
    print(f"✓ {label} key {checked}; stored encrypted.")
    return 0


def cmd_contacts(args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from apps.api.db import session_scope
    from apps.api.models import tables as m
    from core.pipeline import ensure_default_org, manual_contacts_job, run_contacts_job

    with session_scope() as session:
        org = ensure_default_org(session)
        for d in _domains(args):
            c = session.scalars(select(m.Company).where(
                m.Company.org_id == org.id, m.Company.domain == validate_domain(d))).first()
            if c is None:
                print(f"✗ {d}: not an account yet (scan it first)")
                continue
            job, _ = manual_contacts_job(session, c, use_providers=not args.no_providers)
            try:
                job = run_contacts_job(session, job.id)
            except Exception as exc:
                print(f"✗ {c.domain}: {exc}")
                continue
            r = job.result_json
            cov = ", ".join(f"{x['persona']} {'✓' if x['covered'] else '✗'}"
                            for x in r.get("coverage", []))
            print(f"✓ {c.domain}: +{r['added']} new, {r['from_crm']} from CRM, "
                  f"{r['credits_used']} credits, {r['verified']} verified, "
                  f"{r['pushed_to_crm']} pushed to CRM | {cov}")
            for e in r.get("errors", []):
                print(f"    ! {e}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="signalscout", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("detect", help="live detection, nothing stored")
    d.add_argument("domains", nargs="*")
    d.add_argument("--file")
    d.add_argument("--all-signatures", action="store_true",
                   help="use the whole built-in catalog instead of the workspace library")
    d.add_argument("--json", action="store_true")
    d.set_defaults(fn=cmd_detect)

    s = sub.add_parser("scan", help="detect + score into the database")
    s.add_argument("domains", nargs="*")
    s.add_argument("--file")
    s.add_argument("--force", action="store_true", help="ignore rescan_days")
    s.add_argument("--queue", action="store_true", help="hand off to the Celery workers")
    s.add_argument("--concurrency", type=int, default=4)
    s.add_argument("--no-crm", action="store_true", help="skip stage 3 (CRM sync)")
    s.set_defaults(fn=cmd_scan)

    a = sub.add_parser("accounts", help="ranked accounts")
    a.add_argument("--min-score", type=float)
    a.add_argument("--tech")
    a.set_defaults(fn=cmd_accounts)

    w = sub.add_parser("why", help="score breakdown for one account")
    w.add_argument("domain")
    w.set_defaults(fn=cmd_why)

    c = sub.add_parser("connect-hubspot", help="store a HubSpot token, create properties")
    c.set_defaults(fn=cmd_connect_hubspot)

    k = sub.add_parser("connect-provider", help="store a contact provider / verifier key")
    k.add_argument("provider", choices=["apollo", "pdl", "zerobounce", "neverbounce"])
    k.set_defaults(fn=cmd_connect_provider)

    f = sub.add_parser("contacts", help="find contacts for accounts (stage 4)")
    f.add_argument("domains", nargs="*")
    f.add_argument("--file")
    f.add_argument("--no-providers", action="store_true",
                   help="CRM contacts and verification only; spend no provider credits")
    f.set_defaults(fn=cmd_contacts)

    y = sub.add_parser("sync", help="push current signals to the CRM")
    y.add_argument("domains", nargs="*")
    y.add_argument("--file")
    y.add_argument("--all", action="store_true")
    y.set_defaults(fn=cmd_sync)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())

"""Scan a list of domains through the running stack (API -> Celery workers) and print
ranked accounts with their evidence. Stdlib only.

    python scripts/demo_scan.py [scripts/demo_domains.txt] [--api http://localhost:8000]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path


def call(api: str, method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(api + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?", default=str(Path(__file__).with_name("demo_domains.txt")))
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--timeout", type=float, default=600)
    a = ap.parse_args()

    domains = [ln.split("#")[0].strip() for ln in Path(a.file).read_text().splitlines()]
    domains = [d for d in domains if d]
    t0 = time.time()
    items = call(a.api, "POST", "/api/accounts/scan", {"domains": domains, "force": a.force})
    job_ids = {i["job_id"]: i["domain"] for i in items if i["job_id"]}
    print(f"queued {len(job_ids)} detect jobs")

    pending = set(job_ids)
    while pending and time.time() - t0 < a.timeout:
        for jid in list(pending):
            job = call(a.api, "GET", f"/api/jobs/{jid}")
            final_failure = job["status"] == "failed" and (
                job["attempts"] >= 3 or job["result_json"].get("retryable") is False)
            if job["status"] in ("succeeded", "skipped") or final_failure:
                pending.discard(jid)
                print(f"  {job['status']:9} {job_ids[jid]:18} {job['latency_ms'] or 0:>6} ms"
                      + (f"  {job['error'][:80]}" if job["error"] else ""), flush=True)
        time.sleep(2)
    time.sleep(3)  # let the score stage catch up
    print(f"\ndone in {time.time() - t0:.0f}s; still pending: {len(pending)}\n")

    page = call(a.api, "GET", "/api/accounts?page_size=200")
    print(f"{'score':>6}  {'domain':16} signals (library techs only)")
    for acc in page["items"]:
        score = "-" if acc["score"] is None else f"{acc['score']:.0f}"
        print(f"{score:>6}  {acc['domain']:16} {', '.join(acc['technologies']) or '-'}")

    total_signals = 0
    print("\nevidence:")
    for acc in page["items"]:
        detail = call(a.api, "GET", f"/api/accounts/{acc['id']}")
        for s in detail["signals"]:
            if s["current"]:
                total_signals += 1
                print(f"  {acc['domain']:16} {s['technology']:19} {s['evidence'][:55]:55} "
                      f"<- {s['source'][:45]}")
    print(f"\n{page['total']} accounts, {total_signals} evidenced signals stored")
    return 0 if not pending else 1


if __name__ == "__main__":
    sys.exit(main())

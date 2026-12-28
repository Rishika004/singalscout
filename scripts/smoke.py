"""M1 smoke test against a running `docker compose` stack (stdlib only).

Checks every compose service reports healthy, the API is ready (Postgres+pgvector,
Redis, MinIO, and a fresh worker heartbeat scheduled by beat) and the web app answers.

    python scripts/smoke.py [--api http://localhost:8000] [--web http://localhost:3000]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

SERVICES = {"api", "worker", "beat", "postgres", "redis", "minio", "web"}


def compose_health() -> dict[str, str]:
    out = subprocess.run(
        ["docker", "compose", "ps", "--format", "json"], capture_output=True, text=True, check=True
    ).stdout.strip()
    rows = json.loads(out) if out.startswith("[") else [json.loads(x) for x in out.splitlines()]
    return {r["Service"]: (r.get("Health") or r.get("State", "")) for r in rows}


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except (urllib.error.URLError, OSError) as e:  # not listening yet
        return 0, str(e)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--web", default="http://localhost:3000")
    ap.add_argument("--timeout", type=float, default=60, help="seconds to wait for readiness")
    a = ap.parse_args()

    deadline = time.time() + a.timeout
    while True:
        health = compose_health()
        status, body = get(f"{a.api}/readyz")
        all_healthy = set(health) >= SERVICES and all(health[s] == "healthy" for s in SERVICES)
        if (all_healthy and status == 200) or time.time() > deadline:
            break
        time.sleep(3)

    ok = True
    print("compose services:")
    for s in sorted(SERVICES):
        h = health.get(s, "missing")
        ok &= h == "healthy"
        print(f"  {'OK ' if h == 'healthy' else 'BAD'} {s:9} {h}")

    print(f"\nGET {a.api}/readyz -> {status}")
    try:
        for c in json.loads(body)["checks"]:
            print(f"  {'OK ' if c['ok'] else 'BAD'} {c['name']:15} {c['detail']}")
    except (ValueError, KeyError):
        print("  " + body[:300])
    ok &= status == 200

    for path in ("/api/health", "/"):
        try:
            code, page = get(a.web + path)
        except OSError as e:
            code, page = 0, str(e)
        print(f"GET {a.web}{path} -> {code}")
        ok &= code == 200
    ok &= "SignalScout" in page

    print("\nM1 SMOKE:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

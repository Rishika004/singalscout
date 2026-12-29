"""Will this mailbox's mail be trusted? Free DNS checks for SPF, DKIM and DMARC (§11)."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

Resolver = Callable[[str, str], Awaitable[list[str]]]

FREE_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com",
             "yahoo.com", "icloud.com", "proton.me", "zoho.com"}
DKIM_SELECTORS = {"gmail": ("google",), "outlook": ("selector1", "selector2"),
                  "smtp": ("google", "selector1", "selector2", "default", "mail", "dkim",
                           "k1", "s1", "zoho", "fm1")}
SPF_INCLUDES = {"gmail": "_spf.google.com", "outlook": "spf.protection.outlook.com"}


async def dns_txt(domain: str, rtype: str = "TXT") -> list[str]:
    import dns.asyncresolver
    import dns.exception

    try:
        ans = await dns.asyncresolver.resolve(domain, rtype, lifetime=5)
    except dns.exception.DNSException:
        return []
    return ["".join(s.decode(errors="replace") for s in r.strings) for r in ans]


def _item(ok: bool | None, text: str) -> dict[str, Any]:
    return {"ok": ok, "text": text}


async def check_domain(address: str, provider: str, resolve: Resolver = dns_txt
                       ) -> dict[str, Any]:
    domain = address.rsplit("@", 1)[-1].lower()
    if provider == "local" or domain.endswith((".test", ".invalid", ".localhost", ".example")):
        return {"domain": domain, "skipped": "test address: nothing is delivered"}
    if domain in FREE_MAIL:
        return {"domain": domain, "free_mail": True,
                "spf": _item(True, f"{domain} manages this"),
                "dkim": _item(True, f"{domain} signs your mail"),
                "dmarc": _item(True, f"{domain} manages this"),
                "note": "Free mailboxes have low sending limits and look less trustworthy "
                        "for business email; a mailbox on your own domain is better."}
    txt = await resolve(domain, "TXT")
    spf = next((t for t in txt if t.lower().startswith("v=spf1")), None)
    want = SPF_INCLUDES.get(provider)
    if spf is None:
        spf_item = _item(False, "no SPF record: receivers can't tell this server may send "
                                f"for {domain}")
    elif want and want not in spf:
        spf_item = _item(None, f"SPF exists but doesn't include {want}")
    else:
        spf_item = _item(True, "SPF record found")
    dmarc_txt = next((t for t in await resolve(f"_dmarc.{domain}", "TXT")
                      if t.lower().startswith("v=dmarc1")), None)
    if dmarc_txt is None:
        dmarc_item = _item(False, "no DMARC record (Gmail and Yahoo require one for bulk "
                                  "senders)")
    else:
        policy = re.search(r"\bp=(\w+)", dmarc_txt)
        dmarc_item = _item(True, f"DMARC policy: {policy.group(1) if policy else 'set'}")
    found = None
    for sel in DKIM_SELECTORS.get(provider, DKIM_SELECTORS["smtp"]):
        recs = await resolve(f"{sel}._domainkey.{domain}", "TXT")
        if any("p=" in r for r in recs):
            found = sel
            break
    dkim_item = _item(True, f"DKIM key found (selector {found})") if found else \
        _item(None, "no DKIM key at the usual selectors; check your mail provider's "
                    "DKIM setup")
    return {"domain": domain, "spf": spf_item, "dkim": dkim_item, "dmarc": dmarc_item}

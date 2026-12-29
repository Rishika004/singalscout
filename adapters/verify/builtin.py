"""Free verification: syntax, disposable domains and MX records. It cannot prove a
mailbox exists, so a good address comes back `unknown`, never `valid`."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable

from adapters.base import EmailVerifier
from adapters.registry import register

EMAIL = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}$")
DISPOSABLE = {"mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com",
              "yopmail.com", "trashmail.com", "sharklasers.com", "getnada.com"}


async def _mx(domain: str) -> list[str]:
    import dns.asyncresolver
    import dns.exception
    import dns.resolver

    try:
        ans = await dns.asyncresolver.resolve(domain, "MX", lifetime=5)
        hosts = [str(r.exchange).rstrip(".") for r in ans]
        return [h for h in hosts if h]  # "MX 0 ." (null MX) means: accepts no mail
    except dns.resolver.NXDOMAIN:
        return []
    except dns.resolver.NoAnswer:
        pass  # no MX: RFC 5321 falls back to the domain's own address record
    except dns.exception.DNSException:
        return ["?"]  # lookup failed: don't call it invalid
    for rtype in ("A", "AAAA"):
        try:
            await dns.asyncresolver.resolve(domain, rtype, lifetime=5)
            return [domain]
        except dns.resolver.NoAnswer:
            continue
        except dns.resolver.NXDOMAIN:
            return []
        except dns.exception.DNSException:
            return ["?"]
    return []


@register("verify", "builtin")
class BuiltinVerifier(EmailVerifier):
    name = "builtin"

    def __init__(self, mx_lookup: Callable[[str], Awaitable[list[str]]] = _mx):
        self._mx = mx_lookup

    async def verify(self, email: str) -> str:
        email = (email or "").strip()
        if not EMAIL.match(email) or ".." in email:
            return "invalid"
        domain = email.rsplit("@", 1)[1].lower()
        if domain in DISPOSABLE:
            return "invalid"
        return "unknown" if await self._mx(domain) else "invalid"

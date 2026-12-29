"""Adapter interfaces (§3, §14). Every external tool sits behind one of these.

Concrete adapters live in adapters/<category>/<provider>.py and register themselves
with `adapters.registry.register`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

# --- shared value objects -------------------------------------------------------------

@dataclass(frozen=True)
class EvidencedSignal:
    """A technology found on an account, with the proof (§1 goal 2: no signal without proof)."""

    technology: str
    category: str
    source: str  # URL fetched, or DNS record such as "MX example.com"
    evidence: str  # exact matched text


@dataclass
class ContactCandidate:
    first_name: str
    last_name: str
    title: str | None = None
    email: str | None = None
    linkedin_url: str | None = None
    provider: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    seniority: str | None = None
    email_status: str | None = None  # as reported by the provider, before our verification
    provider_ref: str | None = None
    credits: int = 0  # provider credits this candidate cost

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


@dataclass
class OutboundEmail:
    to: str
    subject: str
    body: str
    from_mailbox: str
    headers: dict[str, str] = field(default_factory=dict)
    thread_id: str | None = None


@dataclass
class MeetingEvent:
    contact_email: str
    starts_at: datetime
    event_id: str
    provider: str


# --- interfaces -----------------------------------------------------------------------

class TechDataProvider(ABC):
    """Detects technologies an account runs (built-in detector, Wappalyzer, BuiltWith...)."""

    name: str

    @abstractmethod
    async def detect(self, domain: str) -> list[EvidencedSignal]: ...


class ContactProvider(ABC):
    """Finds people at an account (Apollo, PDL, Prospeo, CSV...)."""

    name: str

    @abstractmethod
    async def find_contacts(
        self, domain: str, title_keywords: list[str], limit: int = 10,
        seniority: list[str] | None = None,
    ) -> list[ContactCandidate]:
        """People at `domain` whose title matches. Must not spend more than `limit`
        credits; each candidate's `credits` says what it cost."""


class EmailVerifier(ABC):
    """ZeroBounce / NeverBounce / MillionVerifier — run before any send."""

    name: str

    @abstractmethod
    async def verify(self, email: str) -> str:
        """Return one of: valid, invalid, catch_all, unknown. Only `valid` (and, if the
        user allows it, `catch_all`) may ever be emailed."""


class CRM(ABC):
    """System of record (local Postgres CRM, HubSpot, Salesforce...)."""

    name: str

    @abstractmethod
    async def ensure_properties(self, technologies: Iterable[str] = ()) -> None:
        """Create technographic_* company properties on first connect (§5.3), and make
        sure every technology can be stored."""

    @abstractmethod
    async def upsert_company(self, domain: str, properties: dict[str, Any], *,
                             crm_id: str | None = None, name: str | None = None) -> str:
        """Idempotent by domain (reuse crm_id when known). Returns the CRM's company id."""

    @abstractmethod
    async def list_contacts(self, company_crm_id: str) -> list[ContactCandidate]: ...

    @abstractmethod
    async def upsert_contact(self, company_crm_id: str, contact: ContactCandidate) -> str: ...

    @abstractmethod
    async def log_activity(self, company_crm_id: str, note: str, *,
                           timestamp: str | None = None) -> str:
        """Add a note (HTML) to the company's timeline. Returns the note id."""

    def record_url(self, crm_id: str) -> str | None:
        """Link to the company record in the CRM's UI, if it has one."""
        return None


class Mailer(ABC):
    """Gmail API, Microsoft Graph, SMTP, Instantly, Smartlead..."""

    name: str

    @abstractmethod
    async def send(self, message: OutboundEmail) -> str:
        """Send and return the provider message id."""


class LinkedInChannel(ABC):
    """Manual (copy + open profile) by default; partner APIs are opt-in (§5.5)."""

    name: str

    @abstractmethod
    async def deliver(self, profile_url: str, text: str, kind: str) -> dict[str, Any]:
        """kind: 'connect' (<=300 chars) or 'message'."""


class LLM(ABC):
    """OpenAI-compatible JSON chat client with failover (§5.8)."""

    name: str

    @abstractmethod
    async def complete_json(
        self, messages: list[dict[str, str]], schema_hint: dict[str, Any] | None = None
    ) -> dict[str, Any]: ...


class Calendar(ABC):
    """Cal.com, Calendly, Google/Microsoft calendar."""

    name: str

    @abstractmethod
    def booking_link(self) -> str: ...

    @abstractmethod
    def parse_webhook(self, payload: dict[str, Any]) -> MeetingEvent | None: ...

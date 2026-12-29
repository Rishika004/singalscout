"""Stage 6: grounded outreach drafts, and stage 7: approval (§6).

A sequence per contact: email (signal opener), LinkedIn connection note, email (value /
proof), LinkedIn follow-up, email (break-up). The writer only sees verified facts, each with a
short reference (F1, F2...). It must return `claims`, exact pieces of its text tied to a
reference. `core.grounding` rejects any step that says something no fact supports; a
rejected LLM draft is regenerated with the reasons, twice at most, then the template writer
(which only fills sentences from facts) is used instead.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from adapters.base import LLM
from apps.api.models import tables as m
from core.grounding import Claim, Context, FactRef, check_step

log = logging.getLogger("signalscout.outreach")

MAX_ATTEMPTS = 3
OPT_OUT = "If this isn't relevant, just say so and I won't write again."


@dataclass(frozen=True)
class StepSpec:
    step_no: int
    channel: m.StepChannel
    send_after_days: int
    purpose: str


DEFAULT_STEPS = (
    StepSpec(1, m.StepChannel.email, 0, "opener: lead with the technology signal"),
    StepSpec(2, m.StepChannel.linkedin_connect, 1, "connection note, no pitch"),
    StepSpec(3, m.StepChannel.email, 3, "value / proof: what you offer and one proof point"),
    StepSpec(4, m.StepChannel.linkedin_message, 5, "short follow-up after connecting"),
    StepSpec(5, m.StepChannel.email, 7, "break-up: last, polite note"),
)


@dataclass
class Sender:
    name: str = ""
    title: str = ""
    company: str = ""
    website: str = ""
    booking_link: str = ""

    def signoff(self) -> str:
        return self.name or "Thanks"


@dataclass
class Pack:
    """The facts one draft may use, keyed by short reference."""

    facts: dict[str, m.Fact]
    contact: m.Contact
    company: m.Company
    sender: Sender
    target_techs: list[str] = field(default_factory=list)  # in priority order
    catalog: list[str] = field(default_factory=list)  # every technology name to watch for

    @property
    def company_name(self) -> str:
        return self.company.name or self.company.domain

    def refs(self) -> dict[str, FactRef]:
        return {r: FactRef(r, f.text, f.snippet) for r, f in self.facts.items()}

    def by_kind(self, kind: m.FactKind) -> list[tuple[str, m.Fact]]:
        return [(r, f) for r, f in self.facts.items() if _kind(f) == kind.value]

    def context(self) -> Context:
        c = self.contact
        return Context.build(
            names=[c.first_name or "", c.last_name or "", self.company_name,
                   self.company.domain.split(".")[0], self.sender.name, self.sender.company],
            urls=[self.sender.booking_link, self.sender.website],
            technologies=self.catalog)


def _kind(f: m.Fact) -> str:
    return f.kind.value if isinstance(f.kind, m.FactKind) else str(f.kind)


@dataclass
class DraftStep:
    step_no: int
    channel: m.StepChannel
    send_after_days: int
    subject: str | None
    body: str
    claims: list[Claim]


@dataclass
class DraftResult:
    steps: list[DraftStep]
    writer: str
    attempts: int
    issues: list[str] = field(default_factory=list)  # why earlier attempts were rejected


class GroundingFailed(Exception):
    def __init__(self, issues: list[str]):
        super().__init__("; ".join(issues[:5]))
        self.issues = issues


def check_draft(pack: Pack, steps: list[DraftStep]) -> list[str]:
    refs, ctx = pack.refs(), pack.context()
    out = []
    for s in steps:
        for issue in check_step(channel=s.channel.value, subject=s.subject, body=s.body,
                                claims=s.claims, facts=refs, ctx=ctx):
            out.append(f"step {s.step_no}: {issue}")
    return out


# --- template writer (free, always grounded) -------------------------------------------------

def _primary_signal(pack: Pack) -> tuple[str, m.Fact, str] | None:
    signals = pack.by_kind(m.FactKind.signal)
    for tech in pack.target_techs:
        for ref, f in signals:
            if f.text.endswith(f" uses {tech}"):
                return ref, f, tech
    if signals:
        ref, f = signals[0]
        return ref, f, f.text.rsplit(" uses ", 1)[-1]
    return None


def template_draft(pack: Pack, steps: tuple[StepSpec, ...] = DEFAULT_STEPS) -> list[DraftStep]:
    c, s = pack.contact, pack.sender
    first = (c.first_name or "there").split()[0]
    co = pack.company_name
    sig = _primary_signal(pack)
    seller = pack.by_kind(m.FactKind.seller)
    value = seller[0] if seller else None
    proof = seller[1] if len(seller) > 1 else None
    hiring = pack.by_kind(m.FactKind.hiring)
    me = next(((r, f) for r, f in pack.by_kind(m.FactKind.person)
               if f.contact_id == c.id and c.title), None)
    book = f"\n\nIf it's worth 15 minutes, here's my calendar: {s.booking_link}" \
        if s.booking_link else "\n\nWorth a 15-minute call?"
    sign = f"\n\n{s.signoff()}"

    def claim(text: str, ref: str) -> Claim:
        return Claim(text=text, fact_id=ref)

    out: list[DraftStep] = []
    for spec in steps:
        claims: list[Claim] = []
        subject: str | None = None
        if spec.channel == m.StepChannel.email and spec.step_no == 1:
            parts = [f"Hi {first},"]
            if sig:
                ref, _, tech = sig
                line = f"{co} uses {tech}"
                parts.append(f"I noticed {line}, so I thought this might be relevant.")
                claims.append(claim(line, ref))
                subject = f"{tech} at {co}"[:60]
            else:
                subject = f"A question for {co}"[:60]
                parts.append(f"I'm reaching out because {co} looks like a good fit for what "
                             "we do.")
            if me:
                role = f"{c.title} at {co}"
                parts.append(f"I'm writing because of your role as {role}.")
                claims.append(claim(role, me[0]))
            if value:
                parts.append(value[1].text)
                claims.append(claim(value[1].text, value[0]))
            body = "\n\n".join(parts) + book + f"\n\n{OPT_OUT}" + sign
        elif spec.channel == m.StepChannel.linkedin_connect:
            if sig:
                ref, _, tech = sig
                line = f"{co} uses {tech}"
                body = f"Hi {first}, I noticed {line} and would be glad to connect."
                claims.append(claim(line, ref))
            else:
                body = f"Hi {first}, I'd be glad to connect."
            if s.name:
                body += f" {s.name}"
        elif spec.channel == m.StepChannel.email and spec.step_no == 3:
            subject = (f"Re: {sig[2]} at {co}" if sig else f"Following up, {co}")[:60]
            if sig:
                claims.append(claim(sig[2], sig[0]))  # the subject names the technology
            parts = [f"Hi {first},", "Following up on my note."]
            if proof:
                parts.append(proof[1].text)
                claims.append(claim(proof[1].text, proof[0]))
            elif value:
                parts.append(value[1].text)
                claims.append(claim(value[1].text, value[0]))
            if hiring:
                role = hiring[0][1].snippet
                line = f"{co} is hiring: {role}"
                parts.append(f"I also saw that {line}, so the timing may be right.")
                claims.append(claim(line, hiring[0][0]))
            body = "\n\n".join(parts) + book + sign
        elif spec.channel == m.StepChannel.linkedin_message:
            body = f"Thanks for connecting, {first}."
            if value:
                body += f" {value[1].text}"
                claims.append(claim(value[1].text, value[0]))
            body += " Happy to share more if it's useful."
        else:  # break-up email
            subject = f"Closing the loop, {first}"[:60]
            body = (f"Hi {first},\n\nI haven't heard back, so I'll stop here. If the timing "
                    "changes, I'm happy to talk.")
            if s.booking_link:
                body += f"\n\nMy calendar: {s.booking_link}"
            body += sign
        out.append(DraftStep(spec.step_no, spec.channel, spec.send_after_days, subject, body,
                             claims))
    return out


# --- LLM writer ------------------------------------------------------------------------------

SYSTEM = f"""You write short, plain B2B outreach for a salesperson. Strict rules:
- Use ONLY the facts given, by reference (F1, F2...). Never add any other fact: no numbers,
  names, technologies, news, funding, customers or results that are not in a fact you cite.
- Every sentence that states something about the prospect or the sender must contain a claim:
  an exact, word-for-word piece of that sentence, mapped to the fact it comes from.
- Copy each claim's text exactly as it appears in your body.
- Emails: subject at most 60 characters, body at most 110 words, no links except the booking
  link, no spam words, at most one exclamation mark, no placeholders like [Name].
- LinkedIn connection note: at most 260 characters, no pitch. LinkedIn message: at most 70 words.
- Write in the first person as the sender, to the contact by first name. Be specific and brief.
- The first email ends with this exact line before the sign-off: "{OPT_OUT}"
"""

SCHEMA = {"steps": [{"step_no": 1, "subject": "string or null for LinkedIn",
                     "body": "string", "claims": [{"text": "exact text from body",
                                                   "fact": "F1"}]}]}


def llm_messages(pack: Pack, steps: tuple[StepSpec, ...], feedback: list[str]) -> list[dict]:
    c, s = pack.contact, pack.sender
    facts = "\n".join(f"{r}: {f.text}  (source: {f.source_url})" for r, f in pack.facts.items())
    plan = "\n".join(f"step {x.step_no}: {x.channel.value}, day {x.send_after_days}: {x.purpose}"
                     for x in steps)
    user = (f"Prospect: {c.first_name or ''} {c.last_name or ''}, {c.title or 'unknown title'}, "
            f"at {pack.company_name} ({pack.company.domain}).\n"
            f"Sender: {s.name or 'the sender'}, {s.title}, {s.company}. "
            f"Booking link: {s.booking_link or 'none (do not include a link)'}.\n\n"
            f"Facts:\n{facts}\n\nWrite these steps:\n{plan}")
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    if feedback:
        msgs.append({"role": "user", "content": "Your last draft was rejected by the fact "
                     "checker. Fix every problem and return the whole sequence again:\n- "
                     + "\n- ".join(feedback[:12])})
    return msgs


def parse_llm_steps(data: dict[str, Any], steps: tuple[StepSpec, ...]) -> list[DraftStep]:
    by_no = {int(x.get("step_no", 0)): x for x in data.get("steps", []) if isinstance(x, dict)}
    out = []
    for spec in steps:
        raw = by_no.get(spec.step_no)
        if raw is None:
            raise GroundingFailed([f"step {spec.step_no}: missing from the reply"])
        claims = [Claim(text=str(c.get("text", "")), fact_id=str(c.get("fact", "")))
                  for c in raw.get("claims") or [] if isinstance(c, dict)]
        subject = raw.get("subject") if spec.channel == m.StepChannel.email else None
        out.append(DraftStep(spec.step_no, spec.channel, spec.send_after_days,
                             (subject or "").strip() or None, str(raw.get("body", "")).strip(),
                             claims))
    return out


async def llm_draft(llm: LLM, pack: Pack, steps: tuple[StepSpec, ...] = DEFAULT_STEPS,
                    attempts: int = MAX_ATTEMPTS) -> DraftResult:
    feedback: list[str] = []
    history: list[str] = []
    for n in range(1, attempts + 1):
        try:
            data = await llm.complete_json(llm_messages(pack, steps, feedback), SCHEMA)
            draft = parse_llm_steps(data, steps)
            feedback = check_draft(pack, draft)
        except GroundingFailed as exc:
            feedback = exc.issues
        except Exception as exc:  # LLM down, bad JSON: no point retrying the same thing
            history.append(f"attempt {n}: {type(exc).__name__}: {str(exc)[:200]}")
            break
        if not feedback:
            return DraftResult(draft, writer=getattr(llm, "model_name", "llm"), attempts=n,
                               issues=history)
        history += [f"attempt {n}: {i}" for i in feedback]
    raise GroundingFailed(history)


# --- DB: build the pack, write the sequence -------------------------------------------------

def build_pack(session: Session, contact: m.Contact, sender: Sender) -> Pack:
    from core.pipeline import load_library

    company = session.get(m.Company, contact.company_id)
    rows = list(session.scalars(
        select(m.Fact).where(m.Fact.company_id == company.id, m.Fact.is_current.is_(True),
                             (m.Fact.contact_id.is_(None)) | (m.Fact.contact_id == contact.id))
        .order_by(m.Fact.kind, m.Fact.created_at)))
    rows += list(session.scalars(
        select(m.Fact).where(m.Fact.org_id == company.org_id, m.Fact.company_id.is_(None),
                             m.Fact.is_current.is_(True))
        .order_by(m.Fact.created_at)))
    lib = load_library(session, company.org_id)
    targets = [e.technology for e in sorted(lib, key=lambda e: -e.weight) if e.kind == "target"]
    return Pack(facts={f"F{i + 1}": f for i, f in enumerate(rows)}, contact=contact,
                company=company, sender=sender, target_techs=targets,
                catalog=sorted({e.technology for e in lib}, key=len, reverse=True))


def load_sender(session: Session, org_id: uuid.UUID) -> tuple[Sender, m.OutreachSettings]:
    row = session.get(m.OutreachSettings, org_id)
    if row is None:
        row = m.OutreachSettings(org_id=org_id)
        session.add(row)
        session.flush()
    return Sender(name=row.sender_name, title=row.sender_title, company=row.sender_company,
                  website=row.website, booking_link=row.booking_link), row


class NotDraftable(Exception):
    pass


def usable(contact: m.Contact) -> bool:
    return bool(contact.email) and contact.email_status != "invalid"


def suppressed(session: Session, contact: m.Contact) -> bool:
    if not contact.email:
        return False
    email = contact.email.lower()
    return session.scalar(select(m.Suppression.reason).where(
        m.Suppression.org_id == contact.org_id,
        m.Suppression.email_or_domain.in_([email, email.rsplit("@", 1)[-1]])).limit(1)) \
        is not None


def draft_sequence(session: Session, contact: m.Contact, *, llm: LLM | None = None,
                   steps: tuple[StepSpec, ...] = DEFAULT_STEPS,
                   now: datetime | None = None) -> m.Sequence:
    """Draft (or redraft) the contact's sequence and put it in the approval queue."""
    now = now or datetime.now(UTC)
    if not usable(contact):
        raise NotDraftable("contact has no usable email")
    if suppressed(session, contact):
        raise NotDraftable("contact is on the suppression list")
    seq = session.scalars(select(m.Sequence).where(
        m.Sequence.contact_id == contact.id,
        m.Sequence.status.in_([m.SequenceStatus.draft, m.SequenceStatus.pending_approval,
                               m.SequenceStatus.rejected, m.SequenceStatus.approved,
                               m.SequenceStatus.active]))
        .order_by(m.Sequence.created_at.desc()).limit(1)).first()
    if seq is not None and seq.status in (m.SequenceStatus.approved, m.SequenceStatus.active):
        raise NotDraftable(f"sequence already {seq.status.value}; stop it to redraft")

    sender, settings = load_sender(session, contact.org_id)
    pack = build_pack(session, contact, sender)
    result: DraftResult | None = None
    issues: list[str] = []
    if llm is not None:
        async def go() -> DraftResult:
            try:
                return await llm_draft(llm, pack, steps)
            finally:
                if hasattr(llm, "aclose"):
                    await llm.aclose()

        try:
            result = asyncio.run(go())
        except GroundingFailed as exc:
            issues = exc.issues + ["LLM drafts did not pass the fact check; used the "
                                   "template writer instead"]
    if result is None:
        draft = template_draft(pack, steps)
        remaining = check_draft(pack, draft)
        if remaining:  # the template must always pass; if not, it's a bug: fail loudly
            raise GroundingFailed(remaining)
        result = DraftResult(draft, writer="template", attempts=1, issues=issues)

    if seq is None:
        seq = m.Sequence(id=uuid.uuid4(), org_id=contact.org_id, contact_id=contact.id,
                         company_id=contact.company_id, attempts=0, created_at=now)
        session.add(seq)
    else:
        for old in session.scalars(select(m.SequenceStep).where(
                m.SequenceStep.sequence_id == seq.id)):
            session.delete(old)
        session.flush()
    seq.writer, seq.attempts = result.writer, (seq.attempts or 0) + result.attempts
    seq.issues_json, seq.updated_at = result.issues[-20:], now
    seq.decided_at, seq.decision_note = None, None
    for s in result.steps:
        session.add(m.SequenceStep(
            sequence_id=seq.id, channel=s.channel, step_no=s.step_no,
            send_after_days=s.send_after_days, subject=s.subject, body=s.body,
            claims_json=[{"text": c.text, "fact_id": str(pack.facts[c.fact_id].id),
                          "ref": c.fact_id} for c in s.claims],
            warnings_json=[], edited=False, status="draft"))
    _route_for_approval(session, seq, settings, now)
    session.add(m.Activity(org_id=contact.org_id, company_id=contact.company_id,
                           contact_id=contact.id, type="outreach_draft",
                           payload_json={"sequence_id": str(seq.id), "writer": result.writer,
                                         "attempts": result.attempts, "status": seq.status.value},
                           crm_synced=False))
    session.commit()
    return seq


def _route_for_approval(session: Session, seq: m.Sequence, settings: m.OutreachSettings,
                        now: datetime) -> None:
    """Stage 7: manual approval by default; auto-approve only above the set score."""
    seq.status = m.SequenceStatus.pending_approval
    if settings.approval_mode == m.ApprovalMode.auto_above_score and settings.auto_score:
        company = session.get(m.Company, seq.company_id)
        if company and company.score is not None and company.score >= settings.auto_score \
                and not seq.issues_json:
            from core.sending import schedule_sequence

            seq.status = m.SequenceStatus.approved
            seq.decided_at = now
            seq.decision_note = (f"auto-approved: score {company.score:g} is at least "
                                 f"{settings.auto_score:g}")
            schedule_sequence(session, seq, now)


# --- edits by a person -------------------------------------------------------------------------

def recheck_step(session: Session, step: m.SequenceStep) -> list[str]:
    """After a hand edit: drop claims no longer in the text, return warnings."""
    seq = session.get(m.Sequence, step.sequence_id)
    contact = session.get(m.Contact, seq.contact_id)
    sender, _ = load_sender(session, seq.org_id)
    pack = build_pack(session, contact, sender)
    by_id = {str(f.id): r for r, f in pack.facts.items()}
    text = f"{step.subject or ''}\n{step.body}".lower()
    kept, claims = [], []
    for c in step.claims_json or []:
        ref = by_id.get(str(c.get("fact_id")))
        if ref and " ".join(c["text"].lower().split()) in " ".join(text.split()):
            kept.append(c)
            claims.append(Claim(c["text"], ref))
    step.claims_json = kept
    channel = step.channel.value if isinstance(step.channel, m.StepChannel) else step.channel
    return check_step(channel=channel, subject=step.subject, body=step.body, claims=claims,
                      facts=pack.refs(), ctx=pack.context())


def llm_for(session: Session, org_id: uuid.UUID) -> LLM | None:
    from apps.api.services.integrations import make_llm

    return make_llm(session, org_id)


def describe(seq: m.Sequence) -> dict[str, Any]:
    return {"id": str(seq.id), "status": seq.status.value, "writer": seq.writer,
            "attempts": seq.attempts}


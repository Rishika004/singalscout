"""M6: research facts, grounding guard, template + LLM writers, approval queue."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from apps.api.models import tables as m
from core.grounding import Claim, Context, FactRef, check_step, format_issues
from core.outreach import (
    DEFAULT_STEPS,
    GroundingFailed,
    Pack,
    Sender,
    check_draft,
    llm_draft,
    template_draft,
)
from core.research import hiring_facts, site_facts

CATALOG = ["Google Tag Manager", "HubSpot", "Salesforce", "Segment", "Stripe", "Intercom"]


def fact(kind, text, snippet=None, source="https://acme.com/"):
    return m.Fact(id=uuid.uuid4(), kind=kind, text=text, snippet=snippet or text,
                  source_url=source)


def make_pack(*, with_seller=True, with_hiring=True, booking="https://cal.com/riya/15min",
              name="Acme"):
    company = m.Company(id=uuid.uuid4(), org_id=uuid.uuid4(), domain="acme.com", name=name)
    contact = m.Contact(id=uuid.uuid4(), org_id=company.org_id, company_id=company.id,
                        first_name="Asha", last_name="Rao", title="Head of Growth",
                        email="asha@acme.com")
    facts = [fact(m.FactKind.signal, f"{name} uses HubSpot", "js.hs-scripts.com/123.js"),
             fact(m.FactKind.signal, f"{name} uses Segment", "cdn.segment.com/analytics.js"),
             fact(m.FactKind.person, f"Asha Rao is Head of Growth at {name}", "Head of Growth",
                  "record:csv")]
    facts[-1].contact_id = contact.id
    if with_hiring:
        facts.append(fact(m.FactKind.hiring, f"{name} is hiring: Marketing Operations Manager",
                          "Marketing Operations Manager", "https://acme.com/careers"))
    if with_seller:
        facts += [fact(m.FactKind.seller, "We sync HubSpot lists to your ad audiences every hour.",
                       source="https://syncly.io"),
                  fact(m.FactKind.seller, "Lumen cut its ad spend by 18% in two months with us.",
                       source="https://syncly.io/customers/lumen")]
    return Pack(facts={f"F{i + 1}": f for i, f in enumerate(facts)}, contact=contact,
                company=company,
                sender=Sender(name="Riya", company="Syncly", website="https://syncly.io",
                              booking_link=booking),
                target_techs=["HubSpot"], catalog=CATALOG)


def ctx(pack):
    return pack.context()


# --- grounding guard -------------------------------------------------------------------------

def check(pack, body, claims, subject="Quick question", channel="email"):
    return check_step(channel=channel, subject=subject, body=body, claims=claims,
                      facts=pack.refs(), ctx=pack.context())


def test_grounded_sentence_passes():
    p = make_pack()
    body = "Hi Asha,\n\nI noticed Acme uses HubSpot, so this might be relevant.\n\nRiya"
    assert check(p, body, [Claim("Acme uses HubSpot", "F1")]) == []


def test_short_claim_inside_a_longer_one():
    # the subject cites "HubSpot"; the body cites "hubspot.com is hiring: ..." which contains it
    ctx = Context.build(names=["Maria", "hubspot.com"], urls=[], technologies=["HubSpot"])
    facts = {"F1": FactRef("F1", "hubspot.com uses HubSpot", "js.hs-scripts.com"),
             "F2": FactRef("F2", "hubspot.com is hiring: Director, Trust Operations",
                           "Director, Trust Operations")}
    body = ("Hi Maria,\n\nI also saw that hubspot.com is hiring: Director, Trust Operations, "
            "so the timing may be right.")
    claims = [Claim("HubSpot", "F1"),
              Claim("hubspot.com is hiring: Director, Trust Operations", "F2")]
    assert check_step(channel="email", subject="Re: HubSpot at hubspot.com", body=body,
                      claims=claims, facts=facts, ctx=ctx) == []


def test_unknown_fact_and_missing_claim_text():
    p = make_pack()
    issues = check(p, "Hi Asha, Acme uses HubSpot.",
                   [Claim("Acme uses HubSpot", "F99"), Claim("Acme loves Stripe", "F1")])
    assert any("not provided (F99)" in i for i in issues)
    assert any("is not in the message" in i for i in issues)


def test_claim_must_be_supported_by_its_fact():
    p = make_pack()
    body = "Hi Asha, Acme uses HubSpot to run 40 campaigns."
    issues = check(p, body, [Claim("Acme uses HubSpot to run 40 campaigns", "F1")])
    assert any("not supported by its fact" in i for i in issues)


@pytest.mark.parametrize("sentence,needle", [
    ("I saw Acme also uses Salesforce.", "Salesforce"),
    ("Teams like yours save 30% on tooling.", "number (30%)"),
    ("Congrats on the funding round!", "funding"),
    ("I saw that Acme raised money last month.", "raised"),
    ("Our customer Northwind loves it.", "customer"),
    ("Pinecrest and Lumen use us.", '"Lumen"'),
])
def test_uncited_specifics_are_rejected(sentence, needle):
    p = make_pack()
    issues = check(p, f"Hi Asha,\n\n{sentence}\n\nRiya", [])
    assert any(needle in i for i in issues), issues


def test_money_amounts_flag_the_number_not_a_fake_name():
    p = make_pack()
    issues = check(p, "Hi Asha,\n\nCongrats on raising $40M last month.\n\nRiya", [])
    assert any("number (40" in i for i in issues)
    assert not any('names "M"' in i for i in issues)


def test_numbers_in_cited_facts_are_fine_and_durations_are_ignored():
    p = make_pack()
    body = ("Hi Asha,\n\nLumen cut its ad spend by 18% in two months with us.\n\n"
            "Worth a 15-minute call?\n\nRiya")
    assert check(p, body, [Claim("Lumen cut its ad spend by 18% in two months with us", "F6")]) \
        == []


def test_links_only_booking_or_website():
    p = make_pack()
    ok = check(p, "Hi Asha, my calendar: https://cal.com/riya/15min", [])
    bad = check(p, "Hi Asha, see https://evil.example/x", [])
    assert ok == [] and any("evil.example" in i for i in bad)


def test_format_rules():
    assert "email has no subject" in format_issues(channel="email", subject="", body="Hi")
    long_note = "x" * 281
    assert any("connection note" in i for i in format_issues(channel="linkedin_connect",
                                                            subject=None, body=long_note))
    words = " ".join(["word"] * 121)
    assert any("121 words" in i for i in format_issues(channel="email", subject="s", body=words))
    bad = format_issues(channel="email", subject="ACT NOW!!", body="Hi [First Name], click here")
    assert any("placeholder" in i for i in bad) and any("spam" in i for i in bad)
    assert any("shouting" in i for i in bad) or any("exclamation" in i for i in bad)


def test_context_names_are_free_to_use():
    c = Context.build(names=["Asha Rao", "Acme"], urls=[], technologies=[])
    issues = check_step(channel="linkedin_connect", subject=None,
                        body="Hi Asha, glad to connect with someone at Acme.", claims=[],
                        facts={}, ctx=c)
    assert issues == []


# --- template writer --------------------------------------------------------------------------

def test_template_draft_is_always_grounded():
    for kw in ({}, {"with_seller": False}, {"with_hiring": False}, {"booking": ""},
               {"name": "hubspot.com"}):
        p = make_pack(**kw)
        steps = template_draft(p)
        assert [s.channel for s in steps] == [s.channel for s in DEFAULT_STEPS]
        assert check_draft(p, steps) == [], kw


def test_template_leads_with_target_signal_and_cites_it():
    p = make_pack()
    first = template_draft(p)[0]
    assert first.subject == "HubSpot at Acme"
    assert "Acme uses HubSpot" in first.body and "won't write again" in first.body
    assert {c.fact_id for c in first.claims} == {"F1", "F3", "F5"}
    assert "I'm writing because of your role as Head of Growth at Acme." in first.body
    note = template_draft(p)[1]
    assert note.channel == m.StepChannel.linkedin_connect and len(note.body) <= 280


def test_template_without_any_facts():
    p = make_pack(with_seller=False, with_hiring=False)
    p.facts = {}
    steps = template_draft(p)
    assert check_draft(p, steps) == [] and steps[0].subject == "A question for Acme"


# --- LLM writer -----------------------------------------------------------------------------

class ScriptedLLM:
    model_name = "fake/model"

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    async def complete_json(self, messages, schema_hint=None):
        self.calls.append(messages)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def good_reply(p):
    steps = template_draft(p)
    return {"steps": [{"step_no": s.step_no, "subject": s.subject, "body": s.body,
                       "claims": [{"text": c.text, "fact": c.fact_id} for c in s.claims]}
                      for s in steps]}


def test_llm_draft_rejected_then_regenerated_with_feedback():
    p = make_pack()
    bad = good_reply(p)
    bad["steps"][0]["body"] += "\n\nI saw Acme just raised a Series B."
    llm = ScriptedLLM([bad, good_reply(p)])
    res = asyncio.run(llm_draft(llm, p))
    assert res.attempts == 2 and res.writer == "fake/model"
    feedback = llm.calls[1][-1]["content"]
    assert "rejected by the fact checker" in feedback and "raised" in feedback


def test_llm_draft_gives_up_after_three_bad_attempts():
    p = make_pack()
    bad = good_reply(p)
    bad["steps"][2]["claims"] = [{"text": "Acme uses Stripe", "fact": "F1"}]
    with pytest.raises(GroundingFailed) as exc:
        asyncio.run(llm_draft(ScriptedLLM([bad, bad, bad]), p))
    assert sum("attempt" in i for i in exc.value.issues) >= 3


def test_llm_errors_stop_without_retrying():
    p = make_pack()
    llm = ScriptedLLM([RuntimeError("HTTP 401")])
    with pytest.raises(GroundingFailed) as exc:
        asyncio.run(llm_draft(llm, p))
    assert len(llm.calls) == 1 and "HTTP 401" in exc.value.issues[0]


def test_llm_missing_step_is_a_rejection():
    p = make_pack()
    short = good_reply(p)
    short["steps"] = short["steps"][:2]
    with pytest.raises(GroundingFailed):
        asyncio.run(llm_draft(ScriptedLLM([short] * 3), p))


# --- research extractors -----------------------------------------------------------------------

@pytest.mark.parametrize("url,role", [
    ("https://stripe.com/in", "home"), ("https://acme.com/", "home"),
    ("https://stripe.com/in/about", "about"), ("https://acme.com/en-gb/about-us/", "about"),
    ("https://acme.com/careers", "careers"), ("https://acme.com/company/jobs?x=1", "careers"),
    ("https://acme.com/pricing", "other"), ("https://acme.com/blog/about", "about"),
    ("https://careers.hubspot.com/en/", "careers"), ("https://jobs.acme.com/", "careers"),
])
def test_page_role_ignores_locale_prefix(url, role):
    from core.detect import page_role

    assert page_role(url) == role


def test_heading_split_across_tags_has_no_space_before_full_stop():
    html = "<h1>Where the bold go to grow<span>.</span></h1>"
    facts = site_facts("Acme", "https://acme.com/", html)
    assert facts[0].snippet == "Where the bold go to grow."


def test_site_facts_from_meta_and_h1():
    html = ('<html><head><meta name="description" content="Acme helps finance teams close '
            'the books faster."></head><body><h1>Close your books in days</h1></body></html>')
    facts = site_facts("Acme", "https://acme.com/", html)
    assert [f.snippet for f in facts] == ["Acme helps finance teams close the books faster.",
                                          "Close your books in days"]
    assert all(f.source_url == "https://acme.com/" for f in facts)


def test_hiring_facts_pick_role_titles_not_navigation():
    html = """<nav><a>Engineering</a></nav><h2>Why work with us</h2>
    <ul><li><a href="/j/1">Senior Backend Engineer</a></li>
    <li><a href="/j/2">Marketing Operations Manager</a></li>
    <li><a href="/j/3">View all open roles</a></li>
    <li><a href="/s/1">Meet Elizabeth Leong: Premium Customer Support Specialist</a></li>
    <li>We value curiosity and kindness in our team.</li></ul>"""
    roles = [f.snippet for f in hiring_facts("Acme", "https://acme.com/careers", html)]
    assert roles == ["Senior Backend Engineer", "Marketing Operations Manager"]

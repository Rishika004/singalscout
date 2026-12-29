"""Grounding guard for outreach drafts (§6 stage 6).

A draft step comes with `claims`: exact pieces of its text, each tied to a fact. The guard
rejects a step when:

* a claim cites a fact that was not provided, or its text is not in the message;
* a claim is not supported by the fact it cites (too few of its words are in the fact);
* a sentence that cites nothing still says something checkable: a number, a technology,
  a name, or a "news" word such as raised / launched / hired;
* a link other than the booking link or your website appears;
* the format is off: subject or body too long, LinkedIn note over the limit, spam words,
  shouting, placeholders like [Name].

The same checks run on hand edits, as warnings a person can accept.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

EMAIL_MAX_WORDS = 120
SUBJECT_MAX_CHARS = 60
LINKEDIN_CONNECT_MAX = 280  # LinkedIn allows 300; leave room
LINKEDIN_MESSAGE_MAX_WORDS = 80
SUPPORT_RATIO = 0.6

SPAM_WORDS = (
    "act now", "100% free", "risk-free", "risk free", "guarantee", "guaranteed", "no obligation",
    "limited time", "click here", "buy now", "winner", "cash", "urgent", "!!!", "$$$",
    "double your", "earn money", "best price", "lowest price", "special promotion",
    "once in a lifetime", "exclusive deal", "free trial", "free gift", "100%", "amazing",
)
NEWS_WORDS = re.compile(
    r"\b(raised|raising|funding|funded|series [a-f]|seed round|acquired|acquisition|"
    r"launched|launching|announced|announcement|award|awarded|ipo|valuation|revenue|"
    r"customers?|clients?|grew|growth of|doubled|tripled|hired|hiring|expanding into|"
    r"expanded|opened|partnered|partnership with|congrat\w*|recently)\b", re.I)
PLACEHOLDER = re.compile(r"\[[^\]]{1,40}\]|\{\{?[^}]{1,40}\}?\}|<[A-Z_ ]{2,30}>|\bTODO\b|lorem")
URL = re.compile(r"https?://[^\s)>\]]+|www\.[^\s)>\]]+", re.I)
NUMBER = re.compile(
    r"(?<![\w/])\d[\d,.]*%?(?![\d,.]*[- ]?min)"
    r"|\b(?:two|three|four|five|six|seven|eight|nine|ten|hundred|thousand|million|billion)\b",
    re.I)
WORD = re.compile(r"[A-Za-z][A-Za-z0-9'+.-]*[A-Za-z0-9+]|[A-Za-z]")
STOP = set("""a an and are as at be been but by can could did do does for from had has have he
her him his how i if in into is it its just may me might more most my no not of on or our out
over so some such than that the their them then there these they this those to too up us very
was we were what when where which who why will with would you your yours about across after
also any around because before being both each even every few here let lot many much must new
now off only other own same see seem since still sure thing things through under until use used
uses using way well while within without yet""".split())  # noqa: SIM905
FILLER_CAPS = set("""I Hi Hello Hey Dear Thanks Thank Best Regards Cheers Monday Tuesday
Wednesday Thursday Friday Saturday Sunday January February March April May June July August
September October November December LinkedIn Email PS P.S. OK""".split())  # noqa: SIM905


@dataclass
class Claim:
    text: str
    fact_id: str


@dataclass
class FactRef:
    id: str
    text: str
    snippet: str


@dataclass
class Context:
    """Words a message may use without citing anything."""

    names: set[str] = field(default_factory=set)  # contact, company, sender, sender company
    allowed_urls: set[str] = field(default_factory=set)  # booking link, sender website
    technologies: set[str] = field(default_factory=set)  # catalog names to watch for

    @classmethod
    def build(cls, *, names: Iterable[str], urls: Iterable[str],
              technologies: Iterable[str]) -> Context:
        words: set[str] = set()
        for n in names:
            for w in WORD.findall(n or ""):
                words.add(w.lower())
        return cls(names=words, allowed_urls={_url_key(u) for u in urls if u},
                   technologies={t for t in technologies if t})


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\u2019", "'")).strip().lower()


def _url_key(u: str) -> str:
    return re.sub(r"^(https?://)?(www\.)?", "", u.strip().lower()).rstrip("/.,")


def content_words(text: str, ctx: Context) -> set[str]:
    return {w.lower() for w in WORD.findall(text)
            if w.lower() not in STOP and w.lower() not in ctx.names and len(w) > 1}


def sentences(body: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", body)
    return [p.strip() for p in parts if p.strip()]


def _mentions(text: str, term: str) -> bool:
    return re.search(rf"(?<![\w]){re.escape(term)}(?![\w])", text, re.I) is not None


def check_step(*, channel: str, subject: str | None, body: str, claims: list[Claim],
               facts: dict[str, FactRef], ctx: Context) -> list[str]:
    issues: list[str] = []
    text_all = f"{subject or ''}\n{body}"
    norm_body = _norm(text_all)

    # 1-2. claims cite real facts, and are in the message and supported by them
    covered: list[str] = []
    cited_text = ""
    for c in claims:
        fact = facts.get(str(c.fact_id))
        if fact is None:
            issues.append(f'"{c.text[:60]}" cites a fact that was not provided ({c.fact_id})')
            continue
        if _norm(c.text) not in norm_body:
            issues.append(f'claim "{c.text[:60]}" is not in the message')
            continue
        source_words = content_words(f"{fact.text} {fact.snippet}", ctx)
        words = content_words(c.text, ctx)
        if words:
            ratio = len(words & source_words) / len(words)
            if ratio < SUPPORT_RATIO:
                missing = ", ".join(sorted(words - source_words)[:4])
                issues.append(f'"{c.text[:60]}" is not supported by its fact (unsupported: '
                              f"{missing})")
                continue
        covered.append(_norm(c.text))
        cited_text += f" {fact.text} {fact.snippet}"

    # 3. uncited sentences must not state anything checkable
    for raw in sentences(text_all):
        s = _norm(raw)
        rest = s
        for c in sorted(covered, key=len, reverse=True):  # longest first: claims can nest
            rest = rest.replace(c, " ")
        rest_raw = rest
        if not re.search(r"[a-z0-9]", rest_raw):
            continue
        for t in ctx.technologies:
            if _mentions(rest_raw, t) and not _mentions(cited_text, t):
                issues.append(f'"{raw[:60]}" names {t}, which no cited fact mentions')
        for num in NUMBER.findall(rest_raw):
            if not _mentions(cited_text, num):
                issues.append(f'"{raw[:60]}" has a number ({num}) that no cited fact gives')
                break
        news = NEWS_WORDS.search(rest_raw)
        if news:
            issues.append(f'"{raw[:60]}" says "{news.group(0)}" without citing a fact')
        # proper nouns: capitalised words not at the start of the sentence
        words = WORD.findall(_strip_urls(raw))
        for i, w in enumerate(words):
            base = w.split("'")[0]
            if (i == 0 or len(w) < 2 or not w[0].isupper() or base in FILLER_CAPS
                    or w.lower() in ctx.names):
                continue
            if _norm(w) in rest_raw and not _mentions(cited_text, w):
                issues.append(f'"{raw[:60]}" names "{w}", which is not in a cited fact')
                break

    # 4. links
    for u in URL.findall(text_all):
        if _url_key(u) not in ctx.allowed_urls:
            issues.append(f"link {u} is not your booking link or website")

    # 5. format
    issues += format_issues(channel=channel, subject=subject, body=body)
    return _dedupe(issues)


def _strip_urls(s: str) -> str:
    return URL.sub(" ", s)


def format_issues(*, channel: str, subject: str | None, body: str) -> list[str]:
    out: list[str] = []
    words = len(WORD.findall(_strip_urls(body)))
    if channel == "email":
        if not (subject or "").strip():
            out.append("email has no subject")
        elif len(subject) > SUBJECT_MAX_CHARS:
            out.append(f"subject is {len(subject)} characters (max {SUBJECT_MAX_CHARS})")
        if words > EMAIL_MAX_WORDS:
            out.append(f"email is {words} words (max {EMAIL_MAX_WORDS})")
    elif channel == "linkedin_connect":
        if len(body) > LINKEDIN_CONNECT_MAX:
            out.append(f"connection note is {len(body)} characters (max {LINKEDIN_CONNECT_MAX})")
    elif channel == "linkedin_message" and words > LINKEDIN_MESSAGE_MAX_WORDS:
        out.append(f"LinkedIn message is {words} words (max {LINKEDIN_MESSAGE_MAX_WORDS})")
    if not body.strip():
        out.append("message is empty")
    low = f"{subject or ''} {body}".lower()
    for w in SPAM_WORDS:
        if w in low:
            out.append(f'spam phrase "{w}"')
    hit = PLACEHOLDER.search(f"{subject or ''} {body}")
    if hit:
        out.append(f"placeholder left in: {hit.group(0)}")
    if (subject or "").count("!") + body.count("!") > 1:
        out.append("more than one exclamation mark")
    shouting = [w for w in re.findall(r"\b[A-Z]{5,}\b", f"{subject or ''} {body}")]
    if shouting:
        out.append(f"shouting: {shouting[0]}")
    return out


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for i in items:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out

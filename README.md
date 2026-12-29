# SignalScout

An open, self-hosted **AI SDR worker driven by technographic signals**: find companies that run
the technologies you care about (with evidence), write those signals into your CRM, find the
buying group, research each person, and draft grounded outreach for human approval.

> Status: **M7 done**: signal detection engine, signal library and transparent scoring, by
> CLI and API, and stage 3 syncs them to a CRM (built-in local CRM, or HubSpot when
> connected), the web app (M4) lets you scan and browse accounts, and stage 4 (M5) finds the
> buying group, stages 5-7 (M6) research it and draft grounded outreach for your
> approval, and stages 8-9 (M7) send approved sequences and track replies. M8 (workflows)
> is next.
> See the milestone list below.

## Quick start

Needs Docker Desktop (Compose v2.24+).

```powershell
cd signalscout
Copy-Item .env.example .env     # then set SECRET_KEY and MINIO_ROOT_PASSWORD / S3_SECRET_KEY
docker compose up -d --build --wait
python scripts/smoke.py
```

| Service  | URL / port                         | Health check                                   |
|----------|------------------------------------|------------------------------------------------|
| web      | http://localhost:3000              | `GET /api/health`                              |
| api      | http://localhost:8000/docs         | `GET /healthz` (liveness), `GET /readyz` (all deps) |
| worker   | Celery, one queue per stage        | `celery inspect ping`                          |
| beat     | Celery Beat                        | pidfile alive                                  |
| postgres | localhost:5433 (pgvector, PG 16)   | `pg_isready`                                   |
| redis    | localhost:6379                     | `redis-cli ping`                               |
| minio    | localhost:9000, console :9001      | `mc ready local`                               |
| mailpit  | test inbox http://localhost:8025   | `mailpit readyz`                               |

`GET /readyz` returns 200 only when Postgres (with the `vector` extension and migrations
applied), Redis, the MinIO snapshot bucket and the worker are all reachable. The worker check
reads a heartbeat that **beat** schedules every 15 s and a **worker** executes, so a fresh
heartbeat proves broker + scheduler + worker end to end.

Postgres is published on **5433** by default because 5432 is often taken by a local install;
change `POSTGRES_PORT` in `.env` if you like.

## Scanning accounts (M2)

The workspace starts with the §15 example library: HubSpot (+30), Intercom (+15),
Google Tag Manager (+5) as targets; HubSpot and Salesforce as "integrates with" (+10 once);
Salesforce as a disqualifier (−100). New signals since the last scan add +20, and each
matching firmographic (employees 20–500, country IN/US/GB) adds +10.

```powershell
python scripts/demo_scan.py                       # 20 demo domains via API -> workers
docker compose exec api python -m core.cli detect stripe.com --all-signatures   # live, stores nothing
docker compose exec api python -m core.cli scan acme.com beta.io            # detect + score into Postgres
docker compose exec api python -m core.cli accounts                         # ranked, * = new signal
docker compose exec api python -m core.cli why webflow.com                  # score breakdown + evidence
```

API (OpenAPI at http://localhost:8000/docs):

| Endpoint | What it does |
|----------|--------------|
| `POST /api/accounts/scan {domains[], force}` | queue detect → score per domain; same domain + day = same job |
| `POST /api/accounts/import` | CSV with `domain` (+ name, employees, industry, country), then scan |
| `GET /api/accounts?min_score=&tech=&new_signal=&q=&page=` | ranked accounts |
| `GET /api/accounts/{id}` | signals with evidence, score reasons, snapshots, jobs |
| `POST /api/accounts/{id}/rescan` | forced rescan |
| `GET/POST/PUT/DELETE /api/signals/definitions` | signal library (custom regex patterns allowed); edits rescore |
| `GET /api/signals/catalog` | the 38 built-in fingerprints |
| `POST /api/signals/test {domain}` | live test box: matches + evidence, stores nothing |
| `GET/PUT /api/icp` | weights, bonuses, firmographics, live formula; edits rescore |
| `GET/POST /api/personas` | buying-group personas (used from M5) |
| `GET /api/jobs`, `GET /api/jobs/{id}` | job status, attempts, latency, errors |

How detection works: `core/detect.py` fetches `/`, `/pricing`, `/contact`, `/about`,
`/careers` (follows the site to its canonical host, honours robots.txt for `SignalScoutBot`,
0.5 s between requests, 2 MB cap, https then http), reads DNS MX/TXT, and matches the
workspace library (`core/signatures.py` built-ins merged with custom patterns). Each signal
stores the matched text (or the DNS record around the match) and the URL / record it came
from. Raw HTML of every page goes to MinIO; `scan_snapshots` points at it. A technology is
`is_new` when it is present now and was absent in the previous scan.

Limits worth knowing: detection only sees what is in server-rendered HTML, headers, cookies
and DNS. Widgets injected later by a JS bundle or a tag manager (for example intercom.com's
own messenger) are invisible unless the headless render is on (`PLAYWRIGHT_ENABLED=true`,
needs Playwright in the image; it triggers only for near-empty JS shells). Sites behind a WAF
that refuses bots fail with the HTTP status and are not retried.

## CRM sync (M3)

After scoring, stage 3 (`crm_sync` queue) writes each account to the active CRM:

- **Local CRM** (default, no setup): properties stored on the company row, an evidence note
  added to its activity timeline.
- **HubSpot** (when connected): upserts the company by domain (reusing the stored id, else a
  search on `domain`/`www.domain`), writes `technographic_signals` (multi-checkbox),
  `technographic_score`, `technographic_last_scanned`, `technographic_new_signal` in a
  "SignalScout" property group, and adds a note listing every signal with its exact evidence
  and source URL plus the score breakdown.

Rules: a note is added only when the set of signals changes (rescans don't spam the
timeline); accounts with no signals are never created in the CRM (existing ones are still
updated); HTML from scanned sites is escaped in notes; 429/5xx are retried with backoff.

Connect HubSpot with an app access token that has the scopes `crm.objects.companies.read`,
`crm.objects.companies.write`, `crm.schemas.companies.read`, `crm.schemas.companies.write`
(plus contacts scopes for M5, and HubSpot's notes scope). Put it in `.env` as
`HUBSPOT_ACCESS_TOKEN=...` (never commit it), then:

```bash
docker compose exec api python -m core.cli connect-hubspot   # validates, creates properties
docker compose exec api python -m core.cli sync --all          # push existing accounts
```

The token is stored Fernet-encrypted in `integrations` and never returned by the API.

| Endpoint | |
|---|---|
| `GET /api/integrations`, `GET /api/integrations/crm` | connected integrations / active CRM (no secrets) |
| `POST /api/integrations/hubspot` `{"token": ...}` | validate + create properties + store encrypted |
| `DELETE /api/integrations/{id}` | forget credentials (back to local CRM) |
| `POST /api/accounts/{id}/sync`, `POST /api/crm/sync-all` | sync now |

## Web app (M4)

Open http://localhost:3000.

- **Dashboard:** scanned → with signals → score 30+ → in CRM, hot accounts, most common
  signals, signals found per day. An empty workspace offers a one-click demo scan.
- **Accounts:** a filterable table (search, technology, minimum score, new signals). Add domains or
  import a CSV. Select rows to rescan them or sync them to the CRM. It refreshes while scans run.
- **Account detail:** the score as a ledger. Each line opens to the exact evidence that earned
  it, with the matched text highlighted. It also shows every signal with its source, recent
  activity, and a link to the HubSpot record.
- **Signal library:** test any domain live (nothing is saved), add built-in or custom
  technologies, change points, and see the scoring formula.

The browser talks only to the web app; `/backend/*` is proxied to the API
(`API_INTERNAL_URL`), so the API needs no public address or CORS setup.

## Contacts (M5)

Stage 4 (`contacts` queue) for one account:

1. Pulls the contacts already in your CRM. With the built-in CRM, the contacts table is the CRM.
2. Maps everyone to your **personas**. A title must contain one of the persona's words and,
   if the persona lists seniorities, have one of them, e.g. "Head of Growth" counts as Marketing lead
   but "Marketing Manager" doesn't.
3. For each persona with too few usable people, asks **Apollo**, then **People Data Labs**.
   It never spends more than the per-run credit cap (default 10). Apollo search is free
   and only revealing an email costs a credit. PDL costs 1 credit per person returned.
4. Verifies each new email right away, so an invalid one doesn't fill the gap. It uses
   **ZeroBounce** or **NeverBounce** if connected. Otherwise a free check of syntax,
   disposable domains and MX records marks good addresses *unconfirmed*, never *verified*.
5. Pushes new usable contacts to the CRM and associates them with the company. In HubSpot
   they get `signalscout_source = signalscout`, if the key may create contact properties.
   Existing CRM contacts are never modified.

Auto-run after a scan is **off by default** because providers spend credits. Turn it on
under Contacts, "Finding contacts". Without any provider, CRM contacts are still mapped and
verified, and you can import contacts from a CSV for free.

```bash
# keys from .env: APOLLO_API_KEY, PDL_API_KEY, ZEROBOUNCE_API_KEY, NEVERBOUNCE_API_KEY
docker compose exec api python -m core.cli connect-provider apollo   # checked for free
docker compose exec api python -m core.cli contacts acme.com           # spends up to the cap
docker compose exec api python -m core.cli contacts acme.com --no-providers   # free
```

| Endpoint | |
|---|---|
| `GET /api/accounts/{id}/contacts` | buying group: contacts + persona coverage |
| `POST /api/accounts/{id}/find-contacts` `{"use_providers": true}` | run stage 4 now |
| `GET /api/contacts?q=&persona_id=&email_status=&source=` | all contacts |
| `POST /api/contacts/import` (CSV) | add contacts to existing accounts |
| `GET /api/contacts/{id}/facts` | research facts about this person |
| `GET/PUT /api/contact-settings` | auto-run, min score, people per persona, credit cap |
| `PUT/DELETE /api/personas/{id}` | edit personas (contacts are re-mapped) |
| `GET /api/integrations/providers`, `POST /api/integrations/providers/{name}` | provider keys |

## Research and grounded outreach (M6)

**Stage 5, research**, builds the `facts` a draft may use. Each fact has a source URL and the
exact snippet it came from, and the database refuses a fact without one. Research costs nothing
because it only reads what the scan already saved:

| Fact | From |
|---|---|
| Acme uses HubSpot | the signal and its evidence |
| Acme describes itself as: ... | the meta description or first heading of the home / about page |
| Acme is hiring: Marketing Operations Manager | role titles on the careers page |
| Asha Rao is Head of Growth at Acme | the contact's record (LinkedIn, CRM, provider or CSV) |
| your value proposition and proof points | Settings, each with your own page as the source |

**Stage 6, drafting**, writes a five-step sequence per person: email on day 0 (opens with the
signal), LinkedIn connection note on day 1, email on day 3 (value and proof), LinkedIn message on
day 5, and a last email on day 7. Each step lists its `claims`: exact pieces of its text, each
tied to a fact. The **fact check** (`core/grounding.py`) rejects a step when:

- a claim isn't in the text, or isn't backed by the fact it cites;
- an uncited sentence still states something: a number, a technology, a name, or news words
  like *raised*, *launched*, *customers*;
- it links anywhere but your booking link, or breaks the format: email over 120 words,
  subject over 60 characters, connection note over 280 characters, spam phrases, placeholders.

With an AI writer connected (Integrations: Gemini, Groq, OpenAI, Anthropic, Mistral, Ollama or any
OpenAI-compatible endpoint), a rejected draft is regenerated with the checker's reasons, up to 3
times. If it still fails, the **template writer** drafts it instead. The template writer builds
sentences only from facts and is free, so drafting works without any key.

**Stage 7, approval**: every sequence waits in the **Approval queue**. Each highlighted phrase
shows its source. You can edit any step, and an edit gets the same check, shown as warnings you
must confirm. Then approve, approve in bulk, redraft, reject or stop. Auto-approval above a
score is opt-in (Settings). Automatic drafting after contacts are found is off by default.
Approving schedules the sequence; stage 8 sends it (below).

| Endpoint | |
|---|---|
| `POST /api/accounts/{id}/research`, `GET /api/accounts/{id}/facts` | stage 5 |
| `POST /api/accounts/{id}/draft`, `POST /api/contacts/{id}/draft` | stage 6 for the buying group / one person |
| `GET /api/approvals?status=pending_approval` | the queue, with cited facts |
| `PATCH /api/sequences/{id}/steps/{step_id}` | edit a step (re-checked) |
| `POST /api/sequences/{id}/approve\|reject\|regenerate\|stop`, `POST /api/approvals/approve` | decisions |
| `GET/PUT /api/outreach-settings` | sender, offer, proof points, approval mode |
| `GET/POST /api/integrations/llm` | AI writer (the key is checked by listing models only) |

Embeddings (pgvector) stay empty until an embedding provider is added.

## Sending and replies (M7)

**Mailboxes** (Integrations, Email sending):

| Mailbox | Sends with | Reads replies with | Needs |
|---|---|---|---|
| Test outbox | Mailpit on this machine: **nothing is delivered** | Mailpit's API | nothing |
| Google | Gmail API | Gmail API (inbox, read-only) | your OAuth app: `GOOGLE_CLIENT_ID/SECRET` |
| Microsoft | Microsoft Graph | Graph (inbox) | your OAuth app: `MICROSOFT_CLIENT_ID/SECRET` |
| Other | SMTP | IMAP (never marks anything read) | server + app password |

Connecting signs in and sends nothing. A real mailbox **starts paused**: you check its limits
and press *Start sending*. It also can't send until Settings has your name and **postal
address**, and `PUBLIC_URL` is your app's public https address (unsubscribe links point there).
Each mailbox shows its SPF, DKIM and DMARC records.

**Stage 8, send** (`core/sending.py`, Celery beat every minute):

- On approval, day N of the plan becomes a date; the whole thread goes out from one mailbox.
- Per mailbox: a daily cap with a **warm-up** (10 a day, +5 each day, up to the cap), sending
  hours in its own time zone, weekdays only, and a random gap between emails.
- Emails of a sequence go out in order; a late first email pushes the rest back.
- Every email gets a footer with your name, postal address and an **unsubscribe link**, plus
  `List-Unsubscribe` and one-click `List-Unsubscribe-Post` headers (RFC 8058). Follow-ups thread
  under the first email.
- Right before each send: the address must be usable, not on the do-not-contact list, with no
  reply and no booked meeting.
- **Sent at most once**: a step moves scheduled, queued, sending, sent under a row lock. If a
  worker dies mid-send the outcome is unknown, so the step is marked failed for you to check,
  never resent automatically. Errors where nothing went out are retried, up to 3 times.
- LinkedIn steps become tasks in the **Outbox**: copy the text, open the profile, send it
  yourself, mark it sent (§5.5: manual by default).

**Stage 9, replies** (`core/replies.py`, every 2 minutes): inbox messages are matched to a
sequence by their threading headers, by the original message inside a bounce report, or by the
sender being someone you emailed from that mailbox. Mail that matches nothing is never stored.
Replies are sorted by rules (free, and you can relabel): interested, not now, not interested,
referral (with the address they pointed to), out of office, unsubscribe, bounce, other.

| Reply | Effect |
|---|---|
| out of office | nothing: the sequence continues |
| unsubscribe, or the link | address added to do-not-contact; every sequence to it stops |
| bounce (refused, or a delivery report) | the same, the contact is marked invalid, and the mailbox pauses if bounces pass 3% |
| anything else | the sequence stops; it waits in **Replies** for you |

Replies from real mailboxes are also noted on the company's CRM timeline.

| Endpoint | |
|---|---|
| `GET/POST /api/mailboxes`, `PATCH/DELETE /api/mailboxes/{id}`, `POST .../check`, `POST .../poll` | mailboxes |
| `POST /api/mailboxes/oauth/{gmail\|outlook}/start`, `GET /api/mailboxes/oauth/callback` | Google / Microsoft sign-in |
| `GET /api/outbox?view=upcoming\|linkedin\|sent\|failed` | what goes out, and when |
| `POST /api/sequences/{id}/steps/{step_id}/retry\|skip\|done` | step actions |
| `GET /api/replies`, `PATCH /api/replies/{id}` | replies, relabel, mark handled |
| `GET/POST/DELETE /api/suppressions` | do-not-contact |
| `GET/POST /webhooks/unsubscribe/{token}` | public unsubscribe (page at `/u/{token}`) |

## Development (without Docker for the Python side)

```powershell
python -m venv $HOME\.venvs\signalscout          # outside OneDrive to avoid syncing it
& $HOME\.venvs\signalscout\Scripts\pip install -r requirements-dev.txt
& $HOME\.venvs\signalscout\Scripts\ruff check .
& $HOME\.venvs\signalscout\Scripts\python -m pytest -q
```

The migration test runs only when `SIGNALSCOUT_TEST_DATABASE_URL` points at a Postgres with
pgvector (for example the compose one on port 5433); CI always runs it.

New migration after changing `apps/api/models/tables.py`:

```powershell
& $HOME\.venvs\signalscout\Scripts\alembic revision --autogenerate -m "describe change"
```

## Layout (§14)

```
apps/api/        FastAPI: main.py, routers/, models/ (§8 schema), schemas/, services/
apps/web/        Next.js 14 (App Router) + TypeScript + Tailwind
core/            signatures (38 fingerprints), detect, score, library, pipeline, cli;
                 config, crypto (Fernet), idempotency keys, research, outreach, grounding,
                 sending, replies, deliverability
adapters/        base.py interfaces: TechDataProvider, ContactProvider, EmailVerifier, CRM,
                 Mailer, LinkedInChannel, LLM, Calendar; registry.py for name -> adapter;
                 techdata/builtin.py, llm/openai_compat.py (JSON chat + failover),
                 mail/ (smtp + imap, local test outbox, gmail, graph, oauth)
workers/         Celery app, per-stage queues, beat schedule, tasks
migrations/      Alembic (0001 = §8 schema + pgvector; 0002 = one signal per tech, job payloads)
scripts/         smoke.py (stack health), demo_scan.py + demo_domains.txt (M2 demo)
tests/           pytest
```

## Principles

- **Adapters everywhere.** Every external tool is behind an interface in `adapters/base.py`.
  The built-in detector and local CRM mean M1–M4 need no paid tools.
- **Idempotent jobs.** `core.idempotency.job_key("detect", org, domain, day=...)` gives
  deterministic keys; `jobs.idempotency_key` is unique; tasks ack late.
- **Evidence first.** `signals.evidence/source` and `facts.source_url/snippet` are NOT NULL.
  The outreach writer may only state facts that exist in `facts` with a source.
- **Human approval by default.** Auto-send is opt-in per workflow.
- **Secrets.** Only in a gitignored `.env`; integration credentials are Fernet-encrypted in the
  database with `SECRET_KEY`.

## Milestones (§13)

- [x] **M1** Repo + Docker Compose (api, worker, beat, postgres, redis, minio, web) + CI
- [x] **M2** Signal detection engine + signal library + scoring (CLI and API)
- [x] M3 Local CRM + HubSpot adapter
- [x] M4 Frontend: Dashboard, Signal Library, Accounts, Account detail
- [x] M5 Contact providers + persona coverage + email verification
- [x] M6 Research + grounded outreach drafting + Approval Queue UI
- [x] M7 Mailer, sequences, reply tracking, unsubscribe
- [ ] M8 Workflows: scheduled + triggered
- [ ] M9 Chat on-demand worker + SSE live progress
- [ ] M10 Calendar, Slack, Salesforce/Marketo/Pardot, analytics
- [ ] M11 Hardening: rate limits, retries, budgets, audit log, eval set, docs

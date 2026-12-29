// Typed client for the SignalScout API (through the /backend proxy).

export type Kind = "target" | "integrates_with" | "disqualify";

export type AccountSummary = {
  id: string; domain: string; name: string | null; score: number | null;
  employees: number | null; industry: string | null; country: string | null;
  last_scanned_at: string | null; technologies: string[]; new_signals: string[];
};
export type AccountPage = { items: AccountSummary[]; total: number; page: number; page_size: number };
export type Signal = {
  technology: string; category: string; source: string; evidence: string; is_new: boolean;
  first_seen_at: string; last_seen_at: string; current: boolean; match: [number, number] | null;
};
export type Reason = {
  kind: "target" | "integration" | "disqualify" | "new_signal" | "firmographic";
  label: string; points: number; technology?: string | null; evidence?: string | null;
  source?: string | null;
};
export type Job = {
  id: string; idempotency_key: string; stage: string; status: string; attempts: number;
  error: string | null; latency_ms: number | null; company_id: string | null;
  payload_json: Record<string, unknown>; result_json: Record<string, unknown>;
  created_at: string; updated_at?: string | null;
};
export type Snapshot = { url: string; s3_key: string | null; status_code: number | null; fetched_at: string };
export type AccountDetail = AccountSummary & {
  crm_id: string | null; crm_provider: string | null; crm_url: string | null;
  crm_synced_at: string | null; crm_properties: Record<string, string>;
  score_reasons: Reason[]; signals: Signal[]; snapshots: Snapshot[]; jobs: Job[];
};
export type Definition = {
  id: string; technology: string; category: string; kind: Kind; weight: number;
  patterns_json: Record<string, unknown>; builtin: boolean;
};
export type CatalogEntry = { technology: string; category: string; patterns: Record<string, unknown>; in_library: boolean };
export type Evidence = { technology: string; category: string; source: string; evidence: string; match: [number, number] | null };
export type SignalTest = {
  domain: string; signals: Evidence[]; matches: Evidence[];
  pages: { url: string; status_code: number | null; error: string | null; rendered: boolean }[];
  robots_blocked: string[]; mx: string[]; txt: string[]; errors: string[];
};
export type Summary = {
  kpis: { accounts: number; scanned: number; with_signals: number; new_signals: number;
          in_crm: number; avg_score: number | null; jobs_running: number; jobs_failed: number };
  signals_by_day: { day: string; signals: number; new: number }[];
  top_technologies: { technology: string; kind: Kind | null; accounts: number }[];
  funnel: { stage: string; count: number }[];
  hot_accounts: AccountSummary[];
  crm_provider: string;
  hot_threshold: number;
};
export type ScanItem = { domain: string; job_id: string | null; status: string; error: string | null };
export type Icp = {
  firmographics: { employees: [number, number] | null; countries: string[]; industries: string[]; fit_points: number };
  integration_bonus: number; disqualify_penalty: number; new_signal_bonus: number;
  rescan_days: number; formula: string;
};

export class ApiError extends Error {
  constructor(public status: number, message: string, public body: unknown = null) { super(message); }
}

function detail(body: unknown, status: number): string {
  if (body && typeof body === "object" && "detail" in body) {
    const d = (body as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    if (d && typeof d === "object" && "message" in d) return String((d as { message: unknown }).message);
    if (Array.isArray(d)) return d.map((e) => (e as { msg?: string }).msg ?? JSON.stringify(e)).join("; ");
  }
  return `Request failed (HTTP ${status})`;
}

export async function api<T>(path: string, init?: RequestInit & { json?: unknown }): Promise<T> {
  const { json, ...rest } = init ?? {};
  const res = await fetch(`/backend${path}`, {
    ...rest,
    headers: json !== undefined ? { "content-type": "application/json", ...rest.headers } : rest.headers,
    body: json !== undefined ? JSON.stringify(json) : rest.body,
    cache: "no-store",
  });
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, detail(body, res.status), body);
  return body as T;
}

export const DEMO_DOMAINS = [
  "hubspot.com", "intercom.com", "zendesk.com", "shopify.com", "stripe.com", "razorpay.com",
  "freshworks.com", "zoho.com", "segment.com", "mixpanel.com", "amplitude.com", "hotjar.com",
  "calendly.com", "webflow.com", "zapier.com", "postman.com", "chargebee.com", "notion.so",
  "canva.com", "gong.io",
];

export function parseDomains(text: string): string[] {
  return Array.from(new Set(
    text.split(/[\s,;]+/).map((d) => d.trim().toLowerCase()
      .replace(/^https?:\/\//, "").replace(/\/.*$/, "")).filter(Boolean),
  ));
}

export function ago(iso: string | null): string {
  if (!iso) return "never";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

// --- contacts (M5) ---------------------------------------------------------------------------
export type EmailStatus = "valid" | "invalid" | "catch_all" | "unknown" | "unverified" | null;
export type Contact = {
  id: string; company_id: string; company_domain: string; company_name: string | null;
  first_name: string | null; last_name: string | null; title: string | null; seniority: string | null;
  email: string | null; email_status: EmailStatus; email_verifier: string | null;
  linkedin_url: string | null; persona_id: string | null; persona: string | null;
  source: "signalscout" | "crm" | "csv"; provider: string | null;
  crm_id: string | null; crm_provider: string | null; created_at: string;
};
export type Coverage = { persona_id: string; persona: string; covered: boolean; contact_ids: string[] };
export type BuyingGroup = { contacts: Contact[]; coverage: Coverage[]; providers: string[] };
export type ContactPage = { items: Contact[]; total: number; page: number; page_size: number };
export type Persona = { id: string; name: string; title_keywords: string[]; seniority: string[]; departments: string[] };
export type ContactSettings = { auto: boolean; min_score: number; per_persona: number; max_credits: number };
export type ProviderInfo = {
  provider: string; label: string; kind: "contacts" | "verify"; connected: boolean;
  integration_id: string | null; details: Record<string, unknown>;
};

export function fullName(c: Pick<Contact, "first_name" | "last_name">): string {
  return `${c.first_name ?? ""} ${c.last_name ?? ""}`.trim() || "Unnamed";
}

// --- research + outreach (M6) ------------------------------------------------------------------
export type FactKind = "signal" | "site" | "hiring" | "person" | "seller";
export type Fact = { id: string; kind: FactKind; text: string; source_url: string; snippet: string; contact_id: string | null; created_at: string };
export type Claim = { text: string; fact_id: string; ref: string | null };
export type Channel = "email" | "linkedin_connect" | "linkedin_message";
export type Step = {
  id: string; step_no: number; channel: Channel; send_after_days: number; subject: string | null;
  body: string; claims: Claim[]; warnings: string[]; edited: boolean;
  status: StepStatus; due_at: string | null; sent_at: string | null; error: string | null;
};
export type StepStatus = "draft" | "scheduled" | "queued" | "sending" | "sent" | "failed" | "skipped" | "due" | "done";
export type SeqStatus = "draft" | "pending_approval" | "approved" | "active" | "stopped" | "completed" | "rejected";
export type Sequence = {
  id: string; status: SeqStatus; writer: string | null; attempts: number; issues: string[];
  decided_at: string | null; decision_note: string | null; created_at: string; updated_at: string;
  contact: Contact; company: { id: string; domain: string; name: string | null; score: number | null };
  steps: Step[]; facts: Fact[];
  started_at: string | null; stop_reason: string | null; mailbox: string | null;
};
export type ApprovalPage = { items: Sequence[]; total: number; counts: Record<string, number> };
export type ProofPoint = { text: string; source_url: string };
export type OutreachSettings = {
  sender_name: string; sender_title: string; sender_company: string; website: string;
  value_prop: string; booking_link: string; proof_points: ProofPoint[];
  approval_mode: "manual" | "auto_above_score"; auto_score: number | null; auto_draft: boolean;
  postal_address: string;
};
export type LlmStatus = {
  connected: boolean; source: "integration" | "env" | null; integration_id: string | null;
  provider: string | null; model: string | null; base_url: string | null;
  providers: { provider: string; label: string; default_model: string; needs_key: boolean; needs_base_url: boolean }[];
};
export const CHANNEL_LABEL: Record<Channel, string> = {
  email: "Email", linkedin_connect: "LinkedIn connection note", linkedin_message: "LinkedIn message",
};

// --- M7: sending -----------------------------------------------------------------------------

export type DnsItem = { ok: boolean | null; text: string };
export type Dns = { domain?: string; skipped?: string; free_mail?: boolean; note?: string; spf?: DnsItem; dkim?: DnsItem; dmarc?: DnsItem };
export type Mailbox = {
  id: string; provider: "local" | "smtp" | "gmail" | "outlook"; provider_label: string;
  address: string; display_name: string; status: "connected" | "error" | "removed";
  last_error: string | null; paused: boolean; pause_reason: string | null;
  daily_cap: number; warmup: boolean; allowed_today: number; sent_today: number;
  window_start: number; window_end: number; timezone: string; weekdays_only: boolean;
  min_gap_s: number; max_gap_s: number; next_send_at: string | null; blockers: string[];
  reads_replies: boolean; last_polled_at: string | null; dns: Dns; checked_at: string | null;
  live_sequences: number; created_at: string;
};
export type SmtpPreset = { id: string; label: string; smtp_host: string; smtp_port: number; security: string; imap_host: string; imap_port: number };
export type MailboxOptions = {
  test_outbox_url: string; google: boolean; microsoft: boolean; redirect_uri: string;
  public_url: string; public_url_ok: boolean; smtp_presets: SmtpPreset[];
};
export type Person = { id: string; name: string; email: string | null; title: string | null; linkedin_url: string | null };
export type CompanyRef = { id: string; domain: string; name: string | null };
export type OutboxView = "upcoming" | "linkedin" | "sent" | "failed";
export type OutboxItem = {
  step_id: string; sequence_id: string; step_no: number; channel: Channel; subject: string | null;
  body: string; status: StepStatus; due_at: string | null; expected_at: string | null;
  sent_at: string | null; error: string | null; contact: Person; company: CompanyRef;
  mailbox: string | null; test: boolean;
};
export type OutboxPage = { view: OutboxView; items: OutboxItem[]; counts: Record<OutboxView, number>; mailboxes: Mailbox[] };
export type ReplyKind = "interested" | "not_now" | "not_interested" | "referral" | "ooo" | "unsubscribe" | "bounce" | "other";
export type Reply = {
  id: string; kind: ReplyKind; kind_source: "rules" | "person"; from_email: string;
  from_name: string | null; subject: string | null; body: string; received_at: string;
  handled: boolean; referral_email: string | null; sequence_id: string | null;
  stop_reason: string | null; contact: Person | null; company: CompanyRef | null;
  mailbox: string; test: boolean;
};
export type RepliesPage = { items: Reply[]; counts: Record<string, number> };
export type Suppression = { value: string; reason: string; created_at: string };
export const REPLY_LABEL: Record<ReplyKind, string> = {
  interested: "Interested", not_now: "Not now", not_interested: "Not interested", referral: "Referral",
  ooo: "Out of office", unsubscribe: "Unsubscribe", bounce: "Bounced", other: "Other reply",
};
export const STOP_LABEL: Record<string, string> = {
  replied: "they replied", bounced: "the address bounced", unsubscribed: "they unsubscribed",
  meeting: "a meeting was booked", suppressed: "the address is on your do-not-contact list",
  invalid_email: "the address is invalid", manual: "you stopped it",
};

export function when(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", ...(sameYear ? {} : { year: "numeric" }) });
}

"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import clsx from "clsx";
import { ApiError, api, CHANNEL_LABEL, fullName, STOP_LABEL, when, type ApprovalPage, type Fact, type Job, type Sequence, type SeqStatus, type Step } from "@/lib/api";
import { ClaimText } from "@/components/claims";
import { EmailState } from "@/components/contacts";
import { Button, ErrorNote, Input, PageHead, Score } from "@/components/ui";

const TABS: { status: SeqStatus; label: string }[] = [
  { status: "pending_approval", label: "Waiting" },
  { status: "approved", label: "Approved" },
  { status: "active", label: "Sending" },
  { status: "completed", label: "Finished" },
  { status: "rejected", label: "Rejected" },
  { status: "stopped", label: "Stopped" },
];

function isWarningError(e: unknown): boolean {
  return e instanceof ApiError && e.status === 409 && !!(e.body as { detail?: { warnings?: unknown } })?.detail?.warnings;
}

function writerLabel(w: string | null) {
  if (!w || w === "template") return "Template";
  return w.split("/").slice(-1)[0];
}

function StepCard({ seq, step, facts, editable }: { seq: Sequence; step: Step; facts: Map<string, Fact>; editable: boolean }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [subject, setSubject] = useState(step.subject ?? "");
  const [body, setBody] = useState(step.body);
  useEffect(() => { setSubject(step.subject ?? ""); setBody(step.body); }, [step.subject, step.body]);
  const save = useMutation({
    mutationFn: () => api<Sequence>(`/api/sequences/${seq.id}/steps/${step.id}`, {
      method: "PATCH", json: { body, ...(step.channel === "email" ? { subject } : {}) } }),
    onSuccess: () => { setEditing(false); qc.invalidateQueries({ queryKey: ["approvals"] }); },
  });
  const limit = step.channel === "linkedin_connect" ? `${body.length} / 280 characters`
    : `${body.trim().split(/\s+/).filter(Boolean).length} words${step.channel === "email" ? " / 120" : " / 80"}`;
  return (
    <li className="relative pl-6">
      <span aria-hidden className="absolute left-0 top-1.5 h-2.5 w-2.5 rounded-full border-2 border-ink-muted bg-paper" />
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-sm font-semibold">Day {step.send_after_days}<span className="font-normal text-ink-muted">, {CHANNEL_LABEL[step.channel]}</span></p>
        <span className="flex items-center gap-2">
          <StepState step={step} />
          {step.edited && <span className="text-xs text-ink-muted">Edited by you</span>}
          {editable && !editing && <Button variant="ghost" className="px-2 py-0.5" onClick={() => setEditing(true)}>Edit</Button>}
        </span>
      </div>
      {editing ? (
        <form className="mt-2 space-y-2" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
          {step.channel === "email" && (
            <Input value={subject} onChange={(e) => setSubject(e.target.value)} aria-label="Subject" className="w-full" />
          )}
          <textarea value={body} onChange={(e) => setBody(e.target.value)} aria-label="Message"
            rows={Math.min(14, Math.max(4, body.split("\n").length + 1))}
            className="w-full rounded-md border border-rule bg-paper px-2.5 py-2 text-[0.9375rem] leading-relaxed focus:border-ink-muted focus:outline-none" />
          <div className="flex flex-wrap items-center gap-2">
            <Button type="submit" variant="primary" disabled={save.isPending || !body.trim()}>Save edit</Button>
            <Button type="button" variant="ghost" onClick={() => { setEditing(false); setBody(step.body); setSubject(step.subject ?? ""); }}>Cancel</Button>
            <span className="text-xs text-ink-muted">{limit}</span>
          </div>
          <p className="text-xs text-ink-muted">Your edit is checked against the facts too. Highlights stay only where the sourced text is unchanged.</p>
          <ErrorNote error={save.error} />
        </form>
      ) : (
        <div className="mt-1.5 rounded-md border border-rule bg-paper px-4 py-3">
          {step.subject && <p className="mb-2 font-medium"><ClaimText text={step.subject} claims={step.claims} facts={facts} /></p>}
          <ClaimText text={step.body} claims={step.claims} facts={facts} />
        </div>
      )}
      {step.warnings.length > 0 && !editing && (
        <ul className="mt-2 space-y-0.5 text-sm text-fresh">
          {step.warnings.map((w) => <li key={w}>Check: {w}</li>)}
        </ul>
      )}
    </li>
  );
}

function StepState({ step }: { step: Step }) {
  const email = step.channel === "email";
  const text: Partial<Record<Step["status"], string>> = {
    scheduled: step.due_at ? `${email ? "Sends" : "Due"} from ${when(step.due_at)}` : "Scheduled",
    queued: "Sending now", sending: "Sending now",
    sent: `Sent ${when(step.sent_at)}`, done: `You sent it ${when(step.sent_at)}`,
    due: "Due: in your Outbox", failed: "Failed: see Outbox", skipped: "Skipped",
  };
  const t = text[step.status];
  if (!t) return null;
  return <span className={clsx("text-xs", step.status === "failed" ? "text-disqualify" : step.status === "sent" || step.status === "done" ? "text-target" : "text-ink-muted")}>{t}</span>;
}

function Detail({ seq }: { seq: Sequence }) {
  const qc = useQueryClient();
  const facts = useMemo(() => new Map(seq.facts.map((f) => [f.id, f])), [seq.facts]);
  const [note, setNote] = useState("");
  const [warnings, setWarnings] = useState<string[] | null>(null);
  useEffect(() => { setNote(""); setWarnings(null); }, [seq.id]);
  const done = () => qc.invalidateQueries();
  const approve = useMutation({
    mutationFn: (accept: boolean) => api<Sequence>(`/api/sequences/${seq.id}/approve`, { method: "POST", json: { accept_warnings: accept } }),
    onSuccess: done,
    onError: (e) => {
      const d = e instanceof ApiError && (e.body as { detail?: { warnings?: string[] } })?.detail;
      if (d && d.warnings) setWarnings(d.warnings);
    },
  });
  const reject = useMutation({ mutationFn: () => api(`/api/sequences/${seq.id}/reject`, { method: "POST", json: { note: note || null } }), onSuccess: done });
  const regen = useMutation({ mutationFn: () => api<Job>(`/api/sequences/${seq.id}/regenerate`, { method: "POST" }), onSuccess: done });
  const stop = useMutation({ mutationFn: () => api(`/api/sequences/${seq.id}/stop`, { method: "POST" }), onSuccess: done });
  const editable = ["draft", "pending_approval", "rejected"].includes(seq.status);
  const waiting = seq.status === "pending_approval" || seq.status === "draft";
  const busy = approve.isPending || reject.isPending || regen.isPending || stop.isPending;
  const c = seq.contact;
  const fellBack = seq.issues.some((i) => i.includes("template writer"));

  return (
    <article aria-label={`Sequence for ${fullName(c)}`}>
      <header className="flex flex-wrap items-start justify-between gap-4 border-b border-rule pb-4">
        <div>
          <h2 className="text-xl font-semibold">{fullName(c)}</h2>
          <p className="text-ink-soft">{c.title ?? "No title"} at <Link href={`/accounts/${seq.company.id}`} className="underline-offset-2 hover:underline">{seq.company.name || seq.company.domain}</Link></p>
          <p className="mt-1 flex flex-wrap items-baseline gap-2 text-xs"><span className="font-mono">{c.email}</span><EmailState status={c.email_status} />{c.persona && <span className="text-ink-muted">{c.persona}</span>}</p>
        </div>
        <div className="text-right">
          <Score value={seq.company.score} />
          <p className="mt-1 text-xs text-ink-muted">Written by {writerLabel(seq.writer)}{seq.attempts > 1 ? `, draft ${seq.attempts}` : ""}</p>
        </div>
      </header>

      {fellBack && (
        <details className="mt-4 rounded-md bg-mist px-3 py-2 text-sm">
          <summary className="cursor-pointer">The AI draft kept stating things the facts don’t support, so the template wrote this one.</summary>
          <ul className="mt-2 list-disc space-y-0.5 pl-5 text-xs text-ink-soft">{seq.issues.slice(0, 8).map((i) => <li key={i}>{i}</li>)}</ul>
        </details>
      )}
      {seq.decision_note && !waiting && <p className="mt-4 text-sm text-ink-soft">{seq.status === "rejected" ? "Rejected" : "Decision"}: {seq.decision_note}</p>}

      <ol className="mt-5 space-y-6 border-l border-rule pl-0 [&>li]:-ml-[5px]">
        {seq.steps.map((s) => <StepCard key={s.id} seq={seq} step={s} facts={facts} editable={editable} />)}
      </ol>
      <p className="mt-4 text-xs text-ink-muted">Highlighted text comes from a source: hover or tap it to see where. Everything else is wording, not a claim.</p>

      <footer className="sticky bottom-0 mt-6 space-y-2 border-t border-rule bg-mist/95 py-3 backdrop-blur">
        {warnings && (
          <div className="rounded-md bg-paper px-3 py-2 text-sm">
            <p className="font-medium text-fresh">Your edits say things no fact supports:</p>
            <ul className="mt-1 list-disc pl-5 text-ink-soft">{warnings.slice(0, 6).map((w) => <li key={w}>{w}</li>)}</ul>
            <div className="mt-2 flex gap-2">
              <Button variant="primary" disabled={busy} onClick={() => approve.mutate(true)}>Approve anyway</Button>
              <Button variant="ghost" onClick={() => { setWarnings(null); approve.reset(); }}>Keep editing</Button>
            </div>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2">
          {waiting && <Button variant="primary" disabled={busy} onClick={() => approve.mutate(false)}>Approve sequence</Button>}
          {editable && <Button disabled={busy} onClick={() => regen.mutate()}>{regen.isPending ? "Redrafting…" : "Redraft"}</Button>}
          {waiting && (
            <>
              <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Why reject? (optional)" aria-label="Reason for rejecting" className="w-52" />
              <Button variant="danger" disabled={busy} onClick={() => reject.mutate()}>Reject</Button>
            </>
          )}
          {(seq.status === "approved" || seq.status === "active") && (
            <>
              <span className="text-sm text-ink-soft">
                {seq.mailbox ? <>Sending from <span className="font-mono">{seq.mailbox}</span>. Any reply stops it.</>
                  : <>Approved. It sends once you <Link href="/integrations#mail" className="underline-offset-2 hover:underline">connect a mailbox</Link>.</>}
              </span>
              <Button variant="danger" disabled={busy} onClick={() => stop.mutate()}>Stop sequence</Button>
            </>
          )}
          {seq.status === "completed" && <span className="text-sm text-ink-soft">Finished: every step went out with no reply.</span>}
          {seq.status === "stopped" && seq.stop_reason && <span className="text-sm text-ink-soft">Stopped because {STOP_LABEL[seq.stop_reason] ?? seq.stop_reason}.</span>}
          {regen.isSuccess && <span className="text-sm text-ink-muted">Redraft queued. It replaces this draft in a moment.</span>}
        </div>
        <ErrorNote error={(isWarningError(approve.error) ? null : approve.error) || reject.error || regen.error || stop.error} />
      </footer>
    </article>
  );
}

export default function ApprovalsPage() {
  const qc = useQueryClient();
  const [status, setStatus] = useState<SeqStatus>("pending_approval");
  const [openId, setOpenId] = useState<string | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const q = useQuery({
    queryKey: ["approvals", status],
    queryFn: () => api<ApprovalPage>(`/api/approvals?status=${status}&page_size=100`),
    refetchInterval: 5_000,
  });
  const items = q.data?.items ?? [];
  const open = items.find((s) => s.id === openId) ?? items[0];
  useEffect(() => { setPicked(new Set()); setOpenId(null); }, [status]);
  const bulk = useMutation({
    mutationFn: () => api<{ approved: string[]; skipped: { id: string; reason: string }[] }>("/api/approvals/approve", { method: "POST", json: { ids: Array.from(picked) } }),
    onSuccess: () => { setPicked(new Set()); qc.invalidateQueries(); },
  });

  return (
    <>
      <PageHead title="Approval queue" sub="Nothing is sent without your approval. Each highlighted phrase links to the source it came from." />
      <div role="tablist" aria-label="Sequence status" className="mb-4 flex flex-wrap gap-1 border-b border-rule">
        {TABS.map((t) => (
          <button key={t.status} role="tab" aria-selected={status === t.status} onClick={() => setStatus(t.status)}
            className={clsx("-mb-px border-b-2 px-3 py-2 text-sm", status === t.status ? "border-ink font-semibold text-ink" : "border-transparent text-ink-muted hover:text-ink")}>
            {t.label}{q.data?.counts[t.status] ? <span className="ml-1.5 text-ink-muted">{q.data.counts[t.status]}</span> : null}
          </button>
        ))}
      </div>
      <ErrorNote error={q.error || bulk.error} />
      {q.data && items.length === 0 && (
        <div className="rounded-lg border border-dashed border-rule px-6 py-12 text-center">
          <p className="font-medium">{status === "pending_approval" ? "Nothing is waiting for approval." : "Nothing here yet."}</p>
          {status === "pending_approval" && (
            <p className="mt-1 text-sm text-ink-muted">Open an account and choose Draft outreach to write sequences for its buying group.
              <Link href="/accounts" className="ml-1 text-integrates hover:underline">Go to accounts</Link></p>
          )}
        </div>
      )}
      {items.length > 0 && (
        <div className="grid gap-6 lg:grid-cols-[19rem_1fr]">
          <div>
            {status === "pending_approval" && (
              <div className="mb-2 flex items-center justify-between gap-2 text-sm">
                <label className="flex items-center gap-2 text-ink-soft">
                  <input type="checkbox" checked={picked.size === items.length}
                    onChange={(e) => setPicked(e.target.checked ? new Set(items.map((s) => s.id)) : new Set())} />
                  Select all
                </label>
                <Button variant="primary" disabled={!picked.size || bulk.isPending} onClick={() => bulk.mutate()}>
                  Approve {picked.size || ""} selected
                </Button>
              </div>
            )}
            {bulk.data && bulk.data.skipped.length > 0 && (
              <p className="mb-2 text-xs text-fresh">{bulk.data.skipped.length} not approved: {bulk.data.skipped[0].reason}</p>
            )}
            <ul className="divide-y divide-rule overflow-hidden rounded-lg border border-rule bg-paper">
              {items.map((s) => {
                const warn = s.steps.reduce((n, st) => n + st.warnings.length, 0);
                return (
                  <li key={s.id} className={clsx("flex items-start gap-2.5 px-3 py-2.5", open?.id === s.id && "bg-mist")}>
                    {status === "pending_approval" && (
                      <input type="checkbox" className="mt-1" aria-label={`Select ${fullName(s.contact)}`} checked={picked.has(s.id)}
                        onChange={(e) => setPicked((p) => { const n = new Set(p); if (e.target.checked) n.add(s.id); else n.delete(s.id); return n; })} />
                    )}
                    <button type="button" onClick={() => { setOpenId(s.id); if (window.innerWidth < 1024) document.getElementById("seq-detail")?.scrollIntoView({ behavior: "smooth" }); }}
                      className="min-w-0 flex-1 text-left">
                      <p className="truncate font-medium">{fullName(s.contact)}</p>
                      <p className="truncate text-sm text-ink-soft">{s.contact.title}, {s.company.name || s.company.domain}</p>
                      <p className="mt-0.5 text-xs text-ink-muted">
                        {writerLabel(s.writer)}{warn > 0 && <span className="text-fresh">, {warn} to check</span>}
                      </p>
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
          <div id="seq-detail" className="min-w-0">{open && <Detail seq={open} />}</div>
        </div>
      )}
    </>
  );
}

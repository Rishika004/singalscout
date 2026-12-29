"use client";

import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import clsx from "clsx";
import { api, CHANNEL_LABEL, when, type OutboxItem, type OutboxPage, type OutboxView } from "@/lib/api";
import { Button, ErrorNote, PageHead, Panel } from "@/components/ui";

const VIEWS: { id: OutboxView; label: string }[] = [
  { id: "upcoming", label: "Scheduled emails" },
  { id: "linkedin", label: "LinkedIn to send" },
  { id: "sent", label: "Sent" },
  { id: "failed", label: "Failed" },
];

function Who({ it }: { it: OutboxItem }) {
  return (
    <p className="text-sm">
      <span className="font-medium">{it.contact.name}</span>
      <span className="text-ink-muted">{it.contact.title ? `, ${it.contact.title}` : ""} at </span>
      <Link href={`/accounts/${it.company.id}`} className="text-ink-soft underline-offset-2 hover:underline">{it.company.name || it.company.domain}</Link>
    </p>
  );
}

function LinkedInTask({ it }: { it: OutboxItem }) {
  const qc = useQueryClient();
  const [copied, setCopied] = useState(false);
  const act = useMutation({
    mutationFn: (what: "done" | "skip") => api(`/api/sequences/${it.sequence_id}/steps/${it.step_id}/${what}`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["outbox"] }),
  });
  const copy = async () => { await navigator.clipboard.writeText(it.body); setCopied(true); setTimeout(() => setCopied(false), 2000); };
  return (
    <li className="space-y-2 px-4 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <Who it={it} />
        <span className="text-xs text-ink-muted">{CHANNEL_LABEL[it.channel]}, due {when(it.due_at)}</span>
      </div>
      <p className="whitespace-pre-wrap rounded-md bg-mist/60 px-3 py-2 text-[0.9375rem] leading-relaxed">{it.body}</p>
      <div className="flex flex-wrap items-center gap-2">
        <Button onClick={copy}>{copied ? "Copied" : "Copy text"}</Button>
        {it.contact.linkedin_url
          ? <a href={it.contact.linkedin_url} target="_blank" rel="noreferrer" className="rounded-md px-3 py-1.5 text-sm font-medium text-integrates hover:bg-mist">Open their profile</a>
          : <span className="text-xs text-ink-muted">No LinkedIn profile on file: search for them by name.</span>}
        <Button variant="primary" disabled={act.isPending} onClick={() => act.mutate("done")}>I sent it</Button>
        <Button variant="ghost" disabled={act.isPending} onClick={() => act.mutate("skip")}>Skip</Button>
      </div>
      <ErrorNote error={act.error} />
    </li>
  );
}

function EmailRow({ it, view }: { it: OutboxItem; view: OutboxView }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const act = useMutation({
    mutationFn: (what: "retry" | "skip") => api(`/api/sequences/${it.sequence_id}/steps/${it.step_id}/${what}`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["outbox"] }),
  });
  const time = view === "sent" ? `Sent ${when(it.sent_at)}`
    : it.status === "queued" || it.status === "sending" ? "Sending now"
    : it.expected_at ? `Goes out ${when(it.expected_at)}` : it.due_at ? `Due ${when(it.due_at)}, waiting for the mailbox` : "";
  return (
    <li className="px-4 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <Who it={it} />
        <span className={clsx("text-xs tabular-nums", view === "failed" ? "text-disqualify" : "text-ink-muted")}>{time}</span>
      </div>
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}
        className="mt-1 block text-left text-sm text-ink-soft hover:text-ink">
        {it.channel === "email" ? <span className="font-medium">{it.subject}</span> : CHANNEL_LABEL[it.channel]}
        <span className="text-ink-muted">{it.channel === "email" ? ` (email ${it.step_no})` : ""}{it.test ? ", test outbox" : ""}</span>
      </button>
      {open && <p className="mt-2 whitespace-pre-wrap rounded-md bg-mist/60 px-3 py-2 text-[0.9375rem] leading-relaxed">{it.body}</p>}
      {view === "failed" && (
        <div className="mt-2 space-y-2">
          <p className="text-sm text-disqualify">{it.error}</p>
          <div className="flex gap-2">
            <Button disabled={act.isPending} onClick={() => act.mutate("retry")}>Retry</Button>
            <Button variant="ghost" disabled={act.isPending} onClick={() => act.mutate("skip")}>Skip this email</Button>
          </div>
        </div>
      )}
      {view === "upcoming" && it.status === "scheduled" && <Button variant="ghost" className="mt-1 px-2 py-0.5" disabled={act.isPending} onClick={() => act.mutate("skip")}>Skip this email</Button>}
      <ErrorNote error={act.error} />
    </li>
  );
}

export default function OutboxPage() {
  const [view, setView] = useState<OutboxView>("upcoming");
  const q = useQuery({ queryKey: ["outbox", view], queryFn: () => api<OutboxPage>(`/api/outbox?view=${view}`), refetchInterval: 10_000 });
  const d = q.data;
  const empty: Record<OutboxView, string> = {
    upcoming: "Nothing scheduled. Approve a sequence and its emails appear here with the time each goes out.",
    linkedin: "No LinkedIn notes due. When one is, copy it, send it from LinkedIn yourself, and mark it sent.",
    sent: "Nothing sent yet.", failed: "No failed emails.",
  };
  return (
    <>
      <PageHead title="Outbox" sub="What goes out, and when. Emails send from your mailboxes within their hours and limits; LinkedIn notes are yours to send." />
      {d && d.mailboxes.length === 0 && (
        <p className="mb-4 rounded-md bg-mist px-3 py-2 text-sm">No mailbox connected, so nothing sends. <Link href="/integrations#mail" className="font-medium underline-offset-2 hover:underline">Add one in Integrations</Link>.</p>
      )}
      {d && d.mailboxes.length > 0 && (
        <ul className="mb-4 flex flex-wrap gap-2 text-sm">
          {d.mailboxes.map((mb) => (
            <li key={mb.id} className="rounded-md border border-rule bg-paper px-3 py-1.5">
              <span className="font-mono">{mb.address}</span>{" "}
              {mb.blockers.length ? <span className="text-fresh">{mb.blockers[0]}</span>
                : <span className="text-ink-muted">{mb.sent_today} of {mb.allowed_today} today</span>}
            </li>
          ))}
        </ul>
      )}
      <div role="tablist" aria-label="Outbox views" className="mb-4 flex flex-wrap gap-1">
        {VIEWS.map((v) => (
          <button key={v.id} role="tab" aria-selected={view === v.id} onClick={() => setView(v.id)}
            className={clsx("rounded-md px-3 py-1.5 text-sm", view === v.id ? "bg-ink text-paper" : "text-ink-soft hover:bg-mist")}>
            {v.label}{d ? <span className={clsx("ml-1.5 tabular-nums", view === v.id ? "text-paper/70" : "text-ink-muted")}>{d.counts[v.id]}</span> : null}
          </button>
        ))}
      </div>
      <Panel>
        <ErrorNote error={q.error} />
        {!d ? <p className="px-4 py-3 text-sm text-ink-muted">Loading…</p> : d.items.length === 0 ? (
          <p className="px-4 py-6 text-sm text-ink-muted">{empty[view]}</p>
        ) : (
          <ul className="divide-y divide-rule">
            {d.items.map((it) => view === "linkedin" ? <LinkedInTask key={it.step_id} it={it} /> : <EmailRow key={it.step_id} it={it} view={view} />)}
          </ul>
        )}
      </Panel>
    </>
  );
}

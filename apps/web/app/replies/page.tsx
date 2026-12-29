"use client";

import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import clsx from "clsx";
import { api, REPLY_LABEL, STOP_LABEL, when, type RepliesPage, type Reply, type ReplyKind } from "@/lib/api";
import { Button, ErrorNote, PageHead, Panel } from "@/components/ui";

const KIND_STYLE: Record<ReplyKind, string> = {
  interested: "bg-target-wash text-target", referral: "bg-integrates-wash text-integrates",
  not_now: "bg-mist text-ink-soft", not_interested: "bg-mist text-ink-soft", ooo: "bg-mist text-ink-muted",
  unsubscribe: "bg-disqualify-wash text-disqualify", bounce: "bg-disqualify-wash text-disqualify", other: "bg-marker/60 text-ink",
};
const FIXED: ReplyKind[] = ["unsubscribe", "bounce"];
const ORDER: ReplyKind[] = ["interested", "referral", "not_now", "not_interested", "other", "ooo", "unsubscribe", "bounce"];

function ReplyCard({ r }: { r: Reply }) {
  const qc = useQueryClient();
  const patch = useMutation({
    mutationFn: (json: { kind?: ReplyKind; handled?: boolean }) => api<Reply>(`/api/replies/${r.id}`, { method: "PATCH", json }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["replies"] }),
  });
  const fixed = FIXED.includes(r.kind);
  return (
    <li className={clsx("px-4 py-3", r.handled && "opacity-70")}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="text-sm">
            <span className="font-medium">{r.contact?.name || r.from_name || r.from_email}</span>
            {r.company && <> <span className="text-ink-muted">at</span> <Link href={`/accounts/${r.company.id}`} className="text-ink-soft underline-offset-2 hover:underline">{r.company.name || r.company.domain}</Link></>}
          </p>
          <p className="text-xs text-ink-muted"><span className="font-mono">{r.from_email}</span>, {when(r.received_at)}{r.test ? ", test outbox" : ""}</p>
        </div>
        <span className={clsx("rounded px-1.5 py-0.5 text-xs font-medium", KIND_STYLE[r.kind])}>{REPLY_LABEL[r.kind]}{r.kind_source === "person" ? " (you)" : ""}</span>
      </div>
      {r.subject && <p className="mt-2 text-sm font-medium">{r.subject}</p>}
      <p className="mt-1 whitespace-pre-wrap text-[0.9375rem] leading-relaxed">{r.body || <span className="text-ink-muted">(no text)</span>}</p>
      {r.referral_email && <p className="mt-2 text-sm">They pointed you to <span className="font-mono">{r.referral_email}</span>.</p>}
      <p className="mt-2 text-xs text-ink-muted">
        {r.kind === "ooo" ? "Automatic reply: the sequence keeps going." : r.stop_reason ? `Sequence stopped: ${STOP_LABEL[r.stop_reason] ?? r.stop_reason}.` : ""}
        {r.kind === "unsubscribe" || r.kind === "bounce" ? " The address is on your do-not-contact list." : ""}
      </p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {!fixed && (
          <label className="flex items-center gap-1.5 text-sm"><span className="text-ink-muted">Label</span>
            <select value={r.kind} disabled={patch.isPending} onChange={(e) => patch.mutate({ kind: e.target.value as ReplyKind })}
              className="rounded-md border border-rule bg-paper px-2 py-1 text-sm">
              {ORDER.filter((k) => k !== "bounce").map((k) => <option key={k} value={k}>{REPLY_LABEL[k]}</option>)}
            </select>
          </label>
        )}
        <Button variant={r.handled ? "ghost" : "secondary"} disabled={patch.isPending} onClick={() => patch.mutate({ handled: !r.handled })}>
          {r.handled ? "Move back to open" : "Mark as handled"}
        </Button>
        <span className="text-xs text-ink-muted">Answer from your own mailbox: {r.mailbox}</span>
      </div>
      <ErrorNote error={patch.error} />
    </li>
  );
}

export default function RepliesPage() {
  const [view, setView] = useState<"open" | "all">("open");
  const [kind, setKind] = useState<ReplyKind | "">("");
  const q = useQuery({
    queryKey: ["replies", view, kind],
    queryFn: () => api<RepliesPage>(`/api/replies?view=${view}${kind ? `&kind=${kind}` : ""}`),
    refetchInterval: 15_000,
  });
  const d = q.data;
  return (
    <>
      <PageHead title="Replies" sub="Answers to your sequences, sorted by what they say. Any reply stops the sequence, except an out-of-office. Mail that isn’t a reply to a sequence is never stored." />
      <div className="mb-4 flex flex-wrap items-center gap-1">
        {(["open", "all"] as const).map((v) => (
          <button key={v} onClick={() => setView(v)} aria-pressed={view === v}
            className={clsx("rounded-md px-3 py-1.5 text-sm", view === v ? "bg-ink text-paper" : "text-ink-soft hover:bg-mist")}>
            {v === "open" ? "To handle" : "All"}{d ? <span className={clsx("ml-1.5 tabular-nums", view === v ? "text-paper/70" : "text-ink-muted")}>{d.counts[v] ?? 0}</span> : null}
          </button>
        ))}
        <select aria-label="Filter by kind" value={kind} onChange={(e) => setKind(e.target.value as ReplyKind | "")}
          className="ml-2 rounded-md border border-rule bg-paper px-2 py-1.5 text-sm">
          <option value="">Every kind</option>
          {ORDER.map((k) => <option key={k} value={k}>{REPLY_LABEL[k]}{d?.counts[k] ? ` (${d.counts[k]})` : ""}</option>)}
        </select>
      </div>
      <Panel>
        <ErrorNote error={q.error} />
        {!d ? <p className="px-4 py-3 text-sm text-ink-muted">Loading…</p> : d.items.length === 0 ? (
          <p className="px-4 py-6 text-sm text-ink-muted">{view === "open" ? "Nothing to handle. Replies show up here a minute or two after they arrive." : "No replies yet."}</p>
        ) : <ul className="divide-y divide-rule">{d.items.map((r) => <ReplyCard key={r.id} r={r} />)}</ul>}
      </Panel>
    </>
  );
}

"use client";

import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import clsx from "clsx";
import { ago, api, type AccountDetail, type Job, type Reason, type ScanItem, type Signal } from "@/lib/api";
import { Button, ErrorNote, EvidenceText, Panel, Score, SourceLink } from "@/components/ui";
import { useActiveJobs } from "@/components/shell";
import { BuyingGroupPanel } from "@/components/buying-group";
import { ResearchPanel } from "@/components/research";

function signalFor(r: Reason, signals: Signal[]): Signal | undefined {
  return signals.find((s) => s.current && r.technology && s.technology.toLowerCase() === r.technology.toLowerCase());
}

/** The score as a ledger: every line is points plus why, and the "why" opens to its proof. */
function Ledger({ a }: { a: AccountDetail }) {
  const [open, setOpen] = useState<number | null>(null);
  const lines = a.score_reasons;
  return (
    <Panel title="Why this score">
      <ol className="px-4 pt-2">
        {lines.map((r, i) => {
          const sig = signalFor(r, a.signals);
          const proof = sig ?? (r.evidence ? { evidence: r.evidence, source: r.source ?? "", match: null } : undefined);
          const isOpen = open === i;
          return (
            <li key={i} className="border-b border-dashed border-rule last:border-0">
              <div className="grid grid-cols-[3.25rem_1fr] items-baseline gap-3 py-2">
                <span className={clsx("text-right font-semibold tabular-nums",
                  r.points > 0 ? "text-target" : r.points < 0 ? "text-disqualify" : "text-ink-muted")}>
                  {r.points > 0 ? `+${r.points}` : r.points === 0 ? "0" : `−${Math.abs(r.points)}`}
                </span>
                <span className="min-w-0">
                  {proof ? (
                    <button type="button" onClick={() => setOpen(isOpen ? null : i)} aria-expanded={isOpen}
                      className="text-left underline decoration-rule decoration-dotted underline-offset-4 hover:decoration-ink-muted">
                      {r.label}
                    </button>
                  ) : <span className={r.points === 0 ? "text-ink-muted" : ""}>{r.label}</span>}
                </span>
              </div>
              {isOpen && proof && (
                <div className="mb-3 ml-[4rem] rounded-md bg-mist px-3 py-2">
                  <EvidenceText text={proof.evidence} match={proof.match} />
                  <p className="mt-1.5">Found on <SourceLink source={proof.source} /></p>
                </div>
              )}
            </li>
          );
        })}
        {!lines.length && <li className="py-3 text-sm text-ink-muted">Not scored yet.</li>}
      </ol>
      <div className="mx-4 mb-3 grid grid-cols-[3.25rem_1fr] items-baseline gap-3 border-t-4 border-double border-ink pt-2">
        <span className="text-right text-xl"><Score value={a.score} /></span>
        <span className="text-sm font-semibold">Score</span>
      </div>
    </Panel>
  );
}

function SignalList({ signals }: { signals: Signal[] }) {
  const current = signals.filter((s) => s.current);
  const gone = signals.filter((s) => !s.current);
  return (
    <Panel title={`Signals found (${current.length})`}>
      <ul className="divide-y divide-rule">
        {current.map((s) => (
          <li key={s.technology} className="px-4 py-3">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <span className="font-medium">{s.technology}
                <span className="ml-2 text-xs font-normal text-ink-muted">{s.category}</span>
                {s.is_new && <span className="ml-2 text-xs font-semibold text-fresh">new since last scan</span>}
              </span>
              <SourceLink source={s.source} />
            </div>
            <EvidenceText className="mt-1.5" text={s.evidence} match={s.match} />
            <p className="mt-1 text-xs text-ink-muted">First seen {new Date(s.first_seen_at).toLocaleDateString()}</p>
          </li>
        ))}
        {!current.length && <li className="px-4 py-6 text-sm text-ink-muted">No tools from the signal library were found on this site or its DNS.</li>}
      </ul>
      {gone.length > 0 && (
        <p className="border-t border-rule px-4 py-2.5 text-xs text-ink-muted">
          No longer detected: {gone.map((s) => s.technology).join(", ")}
        </p>
      )}
    </Panel>
  );
}

function Activity({ a }: { a: AccountDetail }) {
  return (
    <Panel title="Activity">
      <ul className="divide-y divide-rule text-sm">
        {a.jobs.slice(0, 8).map((j: Job) => (
          <li key={j.id} className="grid grid-cols-[6.5rem_5.5rem_1fr] gap-2 px-4 py-2">
            <span className="text-ink-soft">{({ detect: "Scan", score: "Score", crm_sync: "CRM sync", contacts: "Contacts", research: "Research", outreach_draft: "Draft" } as Record<string, string>)[j.stage] ?? j.stage}</span>
            <span className={clsx(j.status === "failed" ? "text-disqualify" : j.status === "succeeded" ? "text-target" : "text-ink-muted")}>{j.status}</span>
            <span className="min-w-0 truncate text-xs text-ink-muted" title={j.error ?? undefined}>
              {j.error ?? (j.result_json?.reason as string | undefined) ?? ago(j.updated_at ?? j.created_at)}
            </span>
          </li>
        ))}
      </ul>
      {a.snapshots.length > 0 && (
        <details className="border-t border-rule px-4 py-2.5 text-sm">
          <summary className="cursor-pointer text-ink-soft">Recently read pages ({a.snapshots.length})</summary>
          <ul className="mt-2 space-y-1 text-xs">
            {a.snapshots.map((s) => (
              <li key={s.url + s.fetched_at} className="flex justify-between gap-2">
                <SourceLink source={s.url} /><span className="text-ink-muted">HTTP {s.status_code ?? "–"}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </Panel>
  );
}

export default function AccountPage({ params }: { params: { id: string } }) {
  const qc = useQueryClient();
  const jobs = useActiveJobs();
  const busy = (jobs.data ?? []).some((j) => j.company_id === params.id);
  const { data: a, error, isLoading } = useQuery({
    queryKey: ["account", params.id],
    queryFn: () => api<AccountDetail>(`/api/accounts/${params.id}`),
    refetchInterval: busy ? 2_000 : false,
  });
  const rescan = useMutation({
    mutationFn: () => api<ScanItem>(`/api/accounts/${params.id}/rescan`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries(),
  });
  const sync = useMutation({
    mutationFn: () => api<Job>(`/api/accounts/${params.id}/sync`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries(),
  });

  if (isLoading) return <p className="text-sm text-ink-muted">Loading…</p>;
  if (error || !a) return <ErrorNote error={error ?? "Account not found"} />;
  const crmName = a.crm_provider === "hubspot" ? "HubSpot" : "built-in CRM";

  return (
    <>
      <Link href="/accounts" className="text-sm text-ink-muted hover:underline">Accounts</Link>
      <div className="mb-7 mt-1 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">{a.name || a.domain}</h1>
          <p className="mt-1 text-sm text-ink-muted">
            <a href={`https://${a.domain}`} target="_blank" rel="noreferrer" className="hover:underline">{a.domain}</a>
            {[a.employees && `${a.employees} employees`, a.industry, a.country].filter(Boolean).map((x) => <span key={String(x)}>, {x}</span>)}
            <span className="ml-3">{busy ? <span className="text-target">Scanning now…</span> : `Scanned ${ago(a.last_scanned_at)}`}</span>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {a.crm_url && a.crm_provider === "hubspot" && (
            <a href={a.crm_url} target="_blank" rel="noreferrer" className="text-sm text-integrates hover:underline">Open in HubSpot</a>
          )}
          <Button disabled={!a.last_scanned_at || sync.isPending} onClick={() => sync.mutate()}
            title={a.crm_synced_at ? `Last synced to ${crmName} ${ago(a.crm_synced_at)}` : undefined}>
            {sync.isSuccess ? "Sync queued" : "Sync to CRM"}
          </Button>
          <Button variant="primary" disabled={busy || rescan.isPending} onClick={() => rescan.mutate()}>
            {busy ? "Scanning…" : "Rescan now"}
          </Button>
        </div>
      </div>
      <ErrorNote error={rescan.error || sync.error} />

      <div className="grid gap-6 lg:grid-cols-[22rem_1fr]">
        <div className="space-y-6">
          <Ledger a={a} />
          <Activity a={a} />
        </div>
        <div className="min-w-0 space-y-6">
          <BuyingGroupPanel accountId={a.id} busy={busy}
            lastJob={a.jobs.find((j) => j.stage === "contacts" && j.status !== "queued" && j.status !== "running")} />
          <SignalList signals={a.signals} />
          <ResearchPanel accountId={a.id} busy={busy} />
        </div>
      </div>
    </>
  );
}

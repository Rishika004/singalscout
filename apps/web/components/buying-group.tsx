"use client";

import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import clsx from "clsx";
import { api, type BuyingGroup, type ContactSettings, type Job, type Sequence } from "@/lib/api";
import { ContactLine, SOURCE_LABEL } from "./contacts";
import { Button, ErrorNote, Panel } from "./ui";

const SEQ_LABEL: Record<string, string> = {
  pending_approval: "Draft waiting for approval", approved: "Sequence approved", rejected: "Draft rejected",
  stopped: "Sequence stopped", active: "Sequence sending", completed: "Sequence finished", draft: "Drafting",
};

export function BuyingGroupPanel({ accountId, busy, lastJob }:
  { accountId: string; busy: boolean; lastJob?: Job }) {
  const qc = useQueryClient();
  const bg = useQuery({
    queryKey: ["buying-group", accountId],
    queryFn: () => api<BuyingGroup>(`/api/accounts/${accountId}/contacts`),
    refetchInterval: busy ? 2_000 : false,
  });
  const settings = useQuery({ queryKey: ["contact-settings"], queryFn: () => api<ContactSettings>("/api/contact-settings") });
  const seqs = useQuery({
    queryKey: ["account-sequences", accountId],
    queryFn: () => api<Sequence[]>(`/api/accounts/${accountId}/sequences`),
    refetchInterval: busy ? 2_000 : false,
  });
  const draft = useMutation({
    mutationFn: () => api<Job[]>(`/api/accounts/${accountId}/draft`, { method: "POST", json: {} }),
    onSuccess: () => qc.invalidateQueries(),
  });
  const seqOf = new Map((seqs.data ?? []).map((s) => [s.contact.id, s]));
  const find = useMutation({
    mutationFn: (useProviders: boolean) => api<Job>(`/api/accounts/${accountId}/find-contacts`,
      { method: "POST", json: { use_providers: useProviders } }),
    onSuccess: () => qc.invalidateQueries(),
  });

  const data = bg.data;
  const hasProviders = (data?.providers.length ?? 0) > 0;
  const byPersona = new Map(data?.coverage.map((c) => [c.persona_id, c]) ?? []);
  const others = data?.contacts.filter((c) => !c.persona_id || !byPersona.has(c.persona_id)) ?? [];
  const r = lastJob?.result_json as undefined | { added?: number; credits_used?: number; errors?: string[]; budget_exhausted?: boolean };

  return (
    <Panel title="Buying group" action={
      <div className="flex flex-wrap items-center gap-2">
        <Button disabled={busy || draft.isPending} onClick={() => draft.mutate()}
          title="Writes a sequence for each person with a usable email; nothing is sent">
          {draft.isPending ? "Queuing…" : "Draft outreach"}
        </Button>
        {hasProviders ? (
          <Button variant="primary" disabled={busy || find.isPending} onClick={() => find.mutate(true)}
            title={`Spends up to ${settings.data?.max_credits ?? "…"} provider credits`}>
            {busy ? "Finding…" : "Find contacts"}
          </Button>
        ) : (
          <Button disabled={busy || find.isPending} onClick={() => find.mutate(false)}>
            {busy ? "Checking…" : "Check CRM and verify"}
          </Button>
        )}
      </div>
    }>
      <ErrorNote error={bg.error || find.error || draft.error} />
      {draft.isSuccess && <p className="px-4 pt-3 text-sm text-ink-soft">Drafting {draft.data.length} {draft.data.length === 1 ? "sequence" : "sequences"}. They appear in the <Link href="/approvals" className="text-integrates hover:underline">approval queue</Link>.</p>}
      {data && (
        <>
          <ul className="divide-y divide-rule">
            {data.coverage.map((cov) => {
              const people = data.contacts.filter((c) => c.persona_id === cov.persona_id);
              return (
                <li key={cov.persona_id} className="px-4 py-3">
                  <p className="flex items-baseline justify-between gap-2">
                    <span className="text-sm font-semibold">{cov.persona}</span>
                    <span className={clsx("text-xs font-medium", cov.covered ? "text-target" : "text-fresh")}>
                      {cov.covered ? `${cov.contact_ids.length} usable` : "Nobody yet"}
                    </span>
                  </p>
                  <ul className="mt-2 space-y-3">
                    {people.map((c) => (
                      <li key={c.id} className="flex items-start justify-between gap-3">
                        <ContactLine c={c} />
                        <span className="shrink-0 text-right text-xs text-ink-muted">
                          {SOURCE_LABEL[c.source]}
                          {seqOf.get(c.id) && <Link href="/approvals" className="mt-0.5 block text-integrates hover:underline">{SEQ_LABEL[seqOf.get(c.id)!.status] ?? seqOf.get(c.id)!.status}</Link>}
                        </span>
                      </li>
                    ))}
                  </ul>
                </li>
              );
            })}
          </ul>
          {others.length > 0 && (
            <details className="border-t border-rule px-4 py-2.5">
              <summary className="cursor-pointer text-sm text-ink-soft">Other people at this company ({others.length})</summary>
              <ul className="mt-2 space-y-3">{others.map((c) => <li key={c.id}><ContactLine c={c} /></li>)}</ul>
            </details>
          )}
          <p className="border-t border-rule px-4 py-2.5 text-xs text-ink-muted">
            {hasProviders
              ? `Asks ${data.providers.join(", then ")} for missing personas only, up to ${settings.data?.max_credits ?? "…"} credits a run. `
              : <>No contact provider is connected, so only your CRM is checked. <Link href="/integrations" className="text-integrates hover:underline">Connect Apollo or People Data Labs</Link> to fill gaps. </>}
            {r && !busy && <span>Last run: {r.added ?? 0} added, {r.credits_used ?? 0} credits used{r.budget_exhausted ? ", credit cap reached" : ""}.</span>}
          </p>
          {r?.errors && r.errors.length > 0 && !busy && (
            <p className="border-t border-rule px-4 py-2 text-xs text-disqualify">{r.errors.slice(0, 3).join("; ")}</p>
          )}
        </>
      )}
    </Panel>
  );
}

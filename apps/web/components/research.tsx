"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type Fact, type Job } from "@/lib/api";
import { Button, ErrorNote, Panel, SourceLink } from "./ui";

const GROUPS: { kind: Fact["kind"]; label: string }[] = [
  { kind: "signal", label: "Technology" },
  { kind: "site", label: "In their own words" },
  { kind: "hiring", label: "Hiring" },
  { kind: "person", label: "People" },
];

export function ResearchPanel({ accountId, busy }: { accountId: string; busy: boolean }) {
  const qc = useQueryClient();
  const facts = useQuery({
    queryKey: ["facts", accountId],
    queryFn: () => api<Fact[]>(`/api/accounts/${accountId}/facts`),
    refetchInterval: busy ? 2_000 : false,
  });
  const run = useMutation({
    mutationFn: () => api<Job>(`/api/accounts/${accountId}/research`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries(),
  });
  const data = facts.data ?? [];
  return (
    <Panel title="Research" action={
      <Button disabled={busy || run.isPending} onClick={() => run.mutate()}>{data.length ? "Research again" : "Research"}</Button>
    }>
      <ErrorNote error={facts.error || run.error} />
      {facts.data && data.length === 0 && (
        <p className="px-4 py-3 text-sm text-ink-muted">No facts yet. Research reads the pages the scan saved and the contact records. It costs nothing.</p>
      )}
      {GROUPS.map((g) => {
        const rows = data.filter((f) => f.kind === g.kind);
        if (!rows.length) return null;
        return (
          <div key={g.kind} className="border-b border-rule px-4 py-3 last:border-0">
            <h3 className="text-xs font-semibold text-ink-muted">{g.label}</h3>
            <ul className="mt-1.5 space-y-2">
              {rows.map((f) => (
                <li key={f.id} className="text-sm">
                  <p>{f.text}</p>
                  <p className="mt-0.5"><SourceLink source={f.source_url} /></p>
                </li>
              ))}
            </ul>
          </div>
        );
      })}
      {data.length > 0 && (
        <p className="border-t border-rule px-4 py-2 text-xs text-ink-muted">Drafts may only state these facts and the ones in your Settings.</p>
      )}
    </Panel>
  );
}

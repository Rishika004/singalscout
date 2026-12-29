"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  createColumnHelper, flexRender, getCoreRowModel, useReactTable, type RowSelectionState,
} from "@tanstack/react-table";
import { ago, api, type AccountPage, type AccountSummary, type Definition, type Job } from "@/lib/api";
import { DemoScan, ScanBox, scanReport, useScan } from "@/components/scan";
import { Button, ErrorNote, Input, PageHead, Panel, Score, TechTag } from "@/components/ui";
import { useActiveJobs } from "@/components/shell";

const col = createColumnHelper<AccountSummary>();
const PAGE_SIZE = 50;

function useFilters() {
  const params = useSearchParams();
  const router = useRouter();
  const get = (k: string) => params.get(k) ?? "";
  const set = (patch: Record<string, string>) => {
    const next = new URLSearchParams(params.toString());
    for (const [k, v] of Object.entries(patch)) { if (v) next.set(k, v); else next.delete(k); }
    if (!("page" in patch)) next.delete("page");
    router.replace(`/accounts${next.size ? `?${next}` : ""}`, { scroll: false });
  };
  return { q: get("q"), tech: get("tech"), minScore: get("min_score"), fresh: get("new"),
           page: Number(get("page") || 1), set };
}

function ImportCsv() {
  const qc = useQueryClient();
  const m = useMutation({
    mutationFn: async (file: File) => {
      const fd = new FormData();
      fd.append("file", file);
      return api<{ imported: number; updated: number; errors: string[]; scans: { status: string; domain: string; job_id: string | null; error: string | null }[] }>(
        "/api/accounts/import", { method: "POST", body: fd });
    },
    onSuccess: () => qc.invalidateQueries(),
  });
  return (
    <div className="space-y-2">
      <label className="text-sm font-medium" htmlFor="csv">Import a CSV</label>
      <p className="text-xs text-ink-muted">Needs a <code className="font-mono">domain</code> column. Optional: name, employees, industry, country.</p>
      <input id="csv" type="file" accept=".csv,text/csv" className="block text-sm file:mr-3 file:rounded-md file:border file:border-rule file:bg-paper file:px-3 file:py-1.5 file:text-sm"
        onChange={(e) => { const f = e.target.files?.[0]; if (f) m.mutate(f); e.target.value = ""; }} />
      {m.isPending && <p className="text-sm text-ink-muted">Importing…</p>}
      {m.data && (
        <p className="text-sm text-ink-soft">
          {m.data.imported} added, {m.data.updated} updated. {scanReport(m.data.scans)}.
          {m.data.errors.length > 0 && <span className="block text-disqualify">{m.data.errors.slice(0, 3).join("; ")}</span>}
        </p>
      )}
      <ErrorNote error={m.error} />
    </div>
  );
}

function AccountsInner() {
  const f = useFilters();
  const qc = useQueryClient();
  const [adding, setAdding] = useState(false);
  const [selection, setSelection] = useState<RowSelectionState>({});
  const [q, setQ] = useState(f.q);
  useEffect(() => { const t = setTimeout(() => { if (q !== f.q) f.set({ q }); }, 300); return () => clearTimeout(t); });

  const jobs = useActiveJobs();
  const busy = (jobs.data?.length ?? 0) > 0;
  const qs = new URLSearchParams({ page: String(f.page), page_size: String(PAGE_SIZE) });
  if (f.q) qs.set("q", f.q);
  if (f.tech) qs.set("tech", f.tech);
  if (f.minScore) qs.set("min_score", f.minScore);
  if (f.fresh) qs.set("new_signal", "true");
  const list = useQuery({
    queryKey: ["accounts", qs.toString()],
    queryFn: () => api<AccountPage>(`/api/accounts?${qs}`),
    placeholderData: keepPreviousData,
    refetchInterval: busy ? 3_000 : false,
  });
  const defs = useQuery({ queryKey: ["definitions"], queryFn: () => api<Definition[]>("/api/signals/definitions") });
  const kindOf = useMemo(() => {
    const rank: Record<string, number> = { target: 0, disqualify: 1, integrates_with: 2 };
    const out: Record<string, string> = {};
    [...(defs.data ?? [])].sort((a, b) => rank[a.kind] - rank[b.kind])
      .forEach((d) => { out[d.technology] ??= d.kind; });
    return out;
  }, [defs.data]);
  const scanningIds = new Set((jobs.data ?? []).map((j) => j.company_id).filter(Boolean));
  const scanningDomains = new Set((jobs.data ?? []).map((j) => (j.payload_json as { domain?: string }).domain).filter(Boolean));

  const columns = useMemo(() => [
    col.display({
      id: "select",
      header: ({ table }) => (
        <input type="checkbox" aria-label="Select all on this page" checked={table.getIsAllRowsSelected()}
          ref={(el) => { if (el) el.indeterminate = table.getIsSomeRowsSelected(); }}
          onChange={table.getToggleAllRowsSelectedHandler()} />
      ),
      cell: ({ row }) => (
        <input type="checkbox" aria-label={`Select ${row.original.domain}`} checked={row.getIsSelected()}
          onChange={row.getToggleSelectedHandler()} />
      ),
    }),
    col.accessor("score", {
      header: "Score",
      cell: (c) => <span className="text-base"><Score value={c.getValue()} /></span>,
    }),
    col.accessor("domain", {
      header: "Company",
      cell: ({ row }) => (
        <Link href={`/accounts/${row.original.id}`} className="font-medium hover:underline">
          {row.original.name || row.original.domain}
          {row.original.name && <span className="ml-2 text-sm font-normal text-ink-muted">{row.original.domain}</span>}
        </Link>
      ),
    }),
    col.accessor("technologies", {
      header: "Signals",
      cell: ({ row }) => {
        const a = row.original;
        if (!a.last_scanned_at) return <span className="text-xs text-ink-muted">Not scanned yet</span>;
        if (!a.technologies.length) return <span className="text-xs text-ink-muted">None found</span>;
        return (
          <span className="flex flex-wrap gap-1">
            {a.technologies.map((t) => <TechTag key={t} name={t} kind={kindOf[t]} fresh={a.new_signals.includes(t)} />)}
          </span>
        );
      },
    }),
    col.accessor("last_scanned_at", {
      header: "Scanned",
      cell: ({ row }) => (scanningIds.has(row.original.id) || scanningDomains.has(row.original.domain))
        ? <span className="text-xs text-target">Scanning…</span>
        : <span className="whitespace-nowrap text-xs text-ink-muted">{ago(row.original.last_scanned_at)}</span>,
    }),
  // eslint-disable-next-line react-hooks/exhaustive-deps
  ], [kindOf, jobs.data]);

  const table = useReactTable({
    data: list.data?.items ?? [], columns, getCoreRowModel: getCoreRowModel(),
    getRowId: (r) => r.id, state: { rowSelection: selection }, onRowSelectionChange: setSelection,
  });
  const selected = table.getSelectedRowModel().rows.map((r) => r.original);

  const rescan = useScan();
  const sync = useMutation({
    mutationFn: (ids: string[]) => Promise.all(ids.map((id) => api<Job>(`/api/accounts/${id}/sync`, { method: "POST" }))),
    onSuccess: () => qc.invalidateQueries(),
  });

  const total = list.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const filtered = Boolean(f.q || f.tech || f.minScore || f.fresh);
  const empty = list.data && total === 0 && !filtered;

  return (
    <>
      <PageHead title="Accounts" sub="Every company you have scanned, highest score first.">
        <Button variant={adding ? "secondary" : "primary"} onClick={() => setAdding((v) => !v)} aria-expanded={adding}>
          {adding ? "Close" : "Add accounts"}
        </Button>
      </PageHead>

      {(adding || empty) && (
        <Panel className="mb-6">
          <div className="grid gap-6 p-4 md:grid-cols-[1fr_1fr_auto]">
            <ScanBox onDone={() => setAdding(false)} />
            <ImportCsv />
            {empty && <div className="space-y-2"><p className="text-sm font-medium">Just looking?</p><DemoScan label="Scan 20 demo companies" /></div>}
          </div>
        </Panel>
      )}

      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Input type="search" placeholder="Search domains" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search domains" className="w-52" />
        <select aria-label="Filter by technology" value={f.tech} onChange={(e) => f.set({ tech: e.target.value })}
          className="rounded-md border border-rule bg-paper px-2 py-1.5 text-sm">
          <option value="">Any technology</option>
          {Array.from(new Set((defs.data ?? []).map((d) => d.technology))).sort().map((t) => <option key={t}>{t}</option>)}
          {f.tech && !(defs.data ?? []).some((d) => d.technology === f.tech) && <option>{f.tech}</option>}
        </select>
        <select aria-label="Minimum score" value={f.minScore} onChange={(e) => f.set({ min_score: e.target.value })}
          className="rounded-md border border-rule bg-paper px-2 py-1.5 text-sm">
          <option value="">Any score</option>
          {[1, 10, 30, 50].map((n) => <option key={n} value={n}>Score {n}+</option>)}
        </select>
        <label className="flex items-center gap-1.5 text-sm">
          <input type="checkbox" checked={!!f.fresh} onChange={(e) => f.set({ new: e.target.checked ? "1" : "" })} />
          New since last scan
        </label>
        {filtered && <Button variant="ghost" onClick={() => { setQ(""); f.set({ q: "", tech: "", min_score: "", new: "" }); }}>Clear filters</Button>}
      </div>

      {selected.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-3 rounded-md bg-ink px-3 py-2 text-sm text-paper" role="region" aria-label="Bulk actions">
          <span>{selected.length} selected</span>
          <Button disabled={rescan.isPending} className="border-transparent"
            onClick={() => rescan.mutate({ domains: selected.map((a) => a.domain), force: true }, { onSuccess: () => setSelection({}) })}>
            Rescan now
          </Button>
          <Button disabled={sync.isPending} className="border-transparent"
            onClick={() => sync.mutate(selected.filter((a) => a.last_scanned_at).map((a) => a.id), { onSuccess: () => setSelection({}) })}>
            Sync to CRM
          </Button>
          <Button variant="ghost" className="text-paper hover:bg-ink-soft" onClick={() => setSelection({})}>Clear selection</Button>
        </div>
      )}
      {rescan.data && <p className="mb-3 text-sm text-ink-muted">Rescan: {scanReport(rescan.data)}.</p>}
      {sync.data && <p className="mb-3 text-sm text-ink-muted">Queued CRM sync for {sync.data.length} {sync.data.length === 1 ? "account" : "accounts"}.</p>}
      <ErrorNote error={list.error || rescan.error || sync.error} />

      <div className="overflow-x-auto rounded-lg border border-rule bg-paper">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-rule text-xs text-ink-muted">
            {table.getHeaderGroups().map((hg) => (
              <tr key={hg.id}>
                {hg.headers.map((h) => (
                  <th key={h.id} scope="col" className={`px-3 py-2 font-medium ${h.id === "score" ? "w-16 text-right" : h.id === "select" ? "w-8" : ""}`}>
                    {flexRender(h.column.columnDef.header, h.getContext())}
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody className="divide-y divide-rule">
            {table.getRowModel().rows.map((r) => (
              <tr key={r.id} className={r.getIsSelected() ? "bg-mist/70" : "hover:bg-mist/40"}>
                {r.getVisibleCells().map((c) => (
                  <td key={c.id} className={`px-3 py-2.5 align-top ${c.column.id === "score" ? "text-right" : ""}`}>
                    {flexRender(c.column.columnDef.cell, c.getContext())}
                  </td>
                ))}
              </tr>
            ))}
            {list.data && !list.data.items.length && (
              <tr><td colSpan={5} className="px-3 py-8 text-center text-sm text-ink-muted">
                {filtered ? "No accounts match these filters." : "No accounts yet. Add some domains above."}
              </td></tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="mt-3 flex items-center justify-between text-sm text-ink-muted">
        <span>{total} {total === 1 ? "account" : "accounts"}</span>
        {pages > 1 && (
          <span className="flex items-center gap-2">
            <Button disabled={f.page <= 1} onClick={() => f.set({ page: String(f.page - 1) })}>Previous</Button>
            Page {f.page} of {pages}
            <Button disabled={f.page >= pages} onClick={() => f.set({ page: String(f.page + 1) })}>Next</Button>
          </span>
        )}
      </div>
    </>
  );
}

export default function AccountsPage() {
  return <Suspense fallback={<p className="text-sm text-ink-muted">Loading…</p>}><AccountsInner /></Suspense>;
}

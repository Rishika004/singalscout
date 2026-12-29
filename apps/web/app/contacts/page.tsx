"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type ContactPage, type ContactSettings, type Persona } from "@/lib/api";
import { ContactLine, SOURCE_LABEL } from "@/components/contacts";
import { Button, ErrorNote, Input, PageHead, Panel } from "@/components/ui";

const SENIORITY = [
  ["c_suite", "C-suite"], ["founder", "Founder"], ["vp", "VP"], ["head", "Head"],
  ["director", "Director"], ["manager", "Manager / lead"], ["senior", "Senior"],
] as const;
const PAGE_SIZE = 50;

function ImportContacts() {
  const qc = useQueryClient();
  const m = useMutation({
    mutationFn: (file: File) => {
      const fd = new FormData();
      fd.append("file", file);
      return api<{ added: number; updated: number; unmatched_domains: string[]; errors: string[] }>(
        "/api/contacts/import", { method: "POST", body: fd });
    },
    onSuccess: () => qc.invalidateQueries(),
  });
  return (
    <div className="space-y-1.5">
      <label htmlFor="contacts-csv" className="text-sm font-medium">Import contacts from a CSV</label>
      <p className="text-xs text-ink-muted">Columns: <code className="font-mono">domain</code>, first_name, last_name (or name), title, email, linkedin_url. Rows attach to accounts you have already scanned.</p>
      <input id="contacts-csv" type="file" accept=".csv,text/csv" className="block text-sm file:mr-3 file:rounded-md file:border file:border-rule file:bg-paper file:px-3 file:py-1.5 file:text-sm"
        onChange={(e) => { const f = e.target.files?.[0]; if (f) m.mutate(f); e.target.value = ""; }} />
      {m.data && (
        <p className="text-sm text-ink-soft">
          {m.data.added} added, {m.data.updated} updated.
          {m.data.unmatched_domains.length > 0 && <span className="block text-fresh">No account yet for {m.data.unmatched_domains.slice(0, 5).join(", ")}{m.data.unmatched_domains.length > 5 ? "…" : ""}. Scan those domains first.</span>}
          {m.data.errors.length > 0 && <span className="block text-disqualify">{m.data.errors.slice(0, 3).join("; ")}</span>}
        </p>
      )}
      <ErrorNote error={m.error} />
    </div>
  );
}

function PersonaEditor({ p, onDone }: { p?: Persona; onDone: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState(p?.name ?? "");
  const [keywords, setKeywords] = useState(p?.title_keywords.join(", ") ?? "");
  const [seniority, setSeniority] = useState<string[]>(p?.seniority ?? []);
  const save = useMutation({
    mutationFn: () => {
      const json = { name: name.trim(), title_keywords: keywords.split(",").map((k) => k.trim()).filter(Boolean),
                     seniority, departments: p?.departments ?? [] };
      return p ? api(`/api/personas/${p.id}`, { method: "PUT", json }) : api("/api/personas", { method: "POST", json });
    },
    onSuccess: () => { qc.invalidateQueries(); onDone(); },
  });
  return (
    <form className="space-y-3 bg-mist/50 px-4 py-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <div className="grid gap-3 sm:grid-cols-[12rem_1fr]">
        <div className="space-y-1">
          <label htmlFor="pname" className="text-sm font-medium">Name</label>
          <Input id="pname" value={name} onChange={(e) => setName(e.target.value)} required className="w-full" />
        </div>
        <div className="space-y-1">
          <label htmlFor="pkw" className="text-sm font-medium">Title contains any of</label>
          <Input id="pkw" value={keywords} onChange={(e) => setKeywords(e.target.value)} required placeholder="marketing, growth, demand gen" className="w-full" />
        </div>
      </div>
      <fieldset>
        <legend className="text-sm font-medium">Seniority <span className="font-normal text-ink-muted">(none ticked = any)</span></legend>
        <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
          {SENIORITY.map(([v, label]) => (
            <label key={v} className="flex items-center gap-1.5 text-sm">
              <input type="checkbox" checked={seniority.includes(v)}
                onChange={(e) => setSeniority((s) => e.target.checked ? [...s, v] : s.filter((x) => x !== v))} />
              {label}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="flex gap-2">
        <Button type="submit" variant="primary" disabled={save.isPending}>{p ? "Save persona" : "Add persona"}</Button>
        <Button type="button" variant="ghost" onClick={onDone}>Cancel</Button>
      </div>
      <ErrorNote error={save.error} />
    </form>
  );
}

function Personas() {
  const qc = useQueryClient();
  const [editing, setEditing] = useState<string | null>(null);
  const personas = useQuery({ queryKey: ["personas"], queryFn: () => api<Persona[]>("/api/personas") });
  const del = useMutation({
    mutationFn: (id: string) => api(`/api/personas/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries(),
  });
  const label = (s: string) => SENIORITY.find(([v]) => v === s)?.[1] ?? s;
  return (
    <Panel title="Personas" action={editing !== "new" && <Button onClick={() => setEditing("new")}>Add persona</Button>}>
      <p className="px-4 pt-3 text-xs text-ink-muted">Who you want to reach at each account. A contact belongs to a persona when their title contains one of its words and, if you tick any, has one of its seniorities.</p>
      {editing === "new" && <div className="mt-3"><PersonaEditor onDone={() => setEditing(null)} /></div>}
      <ul className="mt-2 divide-y divide-rule border-t border-rule">
        {personas.data?.map((p) => editing === p.id ? (
          <li key={p.id}><PersonaEditor p={p} onDone={() => setEditing(null)} /></li>
        ) : (
          <li key={p.id} className="flex items-start justify-between gap-3 px-4 py-2.5">
            <div>
              <p className="font-medium">{p.name}</p>
              <p className="text-sm text-ink-soft">Title contains {p.title_keywords.map((k) => `“${k}”`).join(" or ")}</p>
              <p className="text-xs text-ink-muted">{p.seniority.length ? `Seniority: ${p.seniority.map(label).join(", ")}` : "Any seniority"}</p>
            </div>
            <span className="flex gap-1">
              <Button variant="ghost" onClick={() => setEditing(p.id)}>Edit</Button>
              <Button variant="danger" disabled={del.isPending} onClick={() => del.mutate(p.id)} aria-label={`Remove persona ${p.name}`}>Remove</Button>
            </span>
          </li>
        ))}
        {personas.data?.length === 0 && <li className="px-4 py-3 text-sm text-ink-muted">No personas yet. Add one to start finding contacts.</li>}
      </ul>
    </Panel>
  );
}

function FindingSettings() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["contact-settings"], queryFn: () => api<ContactSettings>("/api/contact-settings") });
  const [s, setS] = useState<ContactSettings | null>(null);
  useEffect(() => { if (q.data) setS(q.data); }, [q.data]);
  const save = useMutation({
    mutationFn: (v: ContactSettings) => api<ContactSettings>("/api/contact-settings", { method: "PUT", json: v }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["contact-settings"] }),
  });
  if (!s) return null;
  const dirty = JSON.stringify(s) !== JSON.stringify(q.data);
  const num = (k: keyof ContactSettings) => (e: React.ChangeEvent<HTMLInputElement>) => setS({ ...s, [k]: Number(e.target.value) });
  return (
    <Panel title="Finding contacts">
      <form className="space-y-3 px-4 py-3" onSubmit={(e) => { e.preventDefault(); save.mutate(s); }}>
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-1" checked={s.auto} onChange={(e) => setS({ ...s, auto: e.target.checked })} />
          <span>Find contacts automatically after a scan, for accounts scoring
            <Input type="number" value={s.min_score} onChange={num("min_score")} aria-label="Minimum score" className="mx-1.5 w-16 py-0.5 text-right" />or more.
            <span className="block text-xs text-ink-muted">Off by default: providers spend paid credits.</span>
          </span>
        </label>
        <label className="flex items-center gap-2 text-sm">
          People per persona
          <Input type="number" min={1} max={5} value={s.per_persona} onChange={num("per_persona")} className="w-16 py-0.5 text-right" />
        </label>
        <label className="flex items-center gap-2 text-sm">
          Credit cap per account, per run
          <Input type="number" min={0} max={500} value={s.max_credits} onChange={num("max_credits")} className="w-20 py-0.5 text-right" />
        </label>
        <div className="flex items-center gap-3">
          <Button type="submit" variant="primary" disabled={!dirty || save.isPending}>Save settings</Button>
          {save.isSuccess && !dirty && <span className="text-sm text-target">Saved</span>}
        </div>
        <ErrorNote error={save.error} />
      </form>
    </Panel>
  );
}

export default function ContactsPage() {
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [persona, setPersona] = useState("");
  const [status, setStatus] = useState("");
  const [source, setSource] = useState("");
  const [page, setPage] = useState(1);
  useEffect(() => { const t = setTimeout(() => { setDebounced(q); setPage(1); }, 300); return () => clearTimeout(t); }, [q]);
  const personas = useQuery({ queryKey: ["personas"], queryFn: () => api<Persona[]>("/api/personas") });
  const qs = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) });
  if (debounced) qs.set("q", debounced);
  if (persona) qs.set("persona_id", persona);
  if (status) qs.set("email_status", status);
  if (source) qs.set("source", source);
  const list = useQuery({ queryKey: ["contacts", qs.toString()], queryFn: () => api<ContactPage>(`/api/contacts?${qs}`), placeholderData: keepPreviousData });
  const total = list.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const select = "rounded-md border border-rule bg-paper px-2 py-1.5 text-sm";

  return (
    <>
      <PageHead title="Contacts" sub="People at your accounts, matched to the personas you want to reach." />
      <div className="grid gap-6 xl:grid-cols-[1fr_22rem]">
        <div className="min-w-0">
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <Input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name, title, email, company" aria-label="Search contacts" className="w-64" />
            <select aria-label="Persona" value={persona} onChange={(e) => { setPersona(e.target.value); setPage(1); }} className={select}>
              <option value="">Any persona</option>
              {personas.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
            <select aria-label="Email status" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }} className={select}>
              <option value="">Any email status</option>
              <option value="valid">Verified</option><option value="catch_all">Catch-all</option>
              <option value="unknown">Unconfirmed</option><option value="invalid">Invalid</option>
            </select>
            <select aria-label="Source" value={source} onChange={(e) => { setSource(e.target.value); setPage(1); }} className={select}>
              <option value="">Any source</option>
              {Object.entries(SOURCE_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </div>
          <ErrorNote error={list.error} />
          <div className="overflow-x-auto rounded-lg border border-rule bg-paper">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-rule text-xs text-ink-muted">
                <tr><th scope="col" className="px-3 py-2 font-medium">Person</th><th scope="col" className="px-3 py-2 font-medium">Account</th><th scope="col" className="px-3 py-2 font-medium">Persona</th><th scope="col" className="px-3 py-2 font-medium">Source</th></tr>
              </thead>
              <tbody className="divide-y divide-rule">
                {list.data?.items.map((c) => (
                  <tr key={c.id} className="align-top hover:bg-mist/40">
                    <td className="max-w-xs px-3 py-2.5"><ContactLine c={c} /></td>
                    <td className="px-3 py-2.5"><Link href={`/accounts/${c.company_id}`} className="hover:underline">{c.company_name || c.company_domain}</Link></td>
                    <td className="px-3 py-2.5 text-ink-soft">{c.persona ?? <span className="text-ink-muted">None</span>}</td>
                    <td className="px-3 py-2.5 text-xs text-ink-muted">{SOURCE_LABEL[c.source]}{c.provider && c.source === "signalscout" ? ` (${c.provider})` : ""}</td>
                  </tr>
                ))}
                {list.data && !list.data.items.length && (
                  <tr><td colSpan={4} className="px-3 py-8 text-center text-sm text-ink-muted">
                    {debounced || persona || status || source ? "No contacts match these filters." : "No contacts yet. Open an account and choose Find contacts, or import a CSV."}
                  </td></tr>
                )}
              </tbody>
            </table>
          </div>
          <div className="mt-3 flex items-center justify-between text-sm text-ink-muted">
            <span>{total} {total === 1 ? "contact" : "contacts"}</span>
            {pages > 1 && (
              <span className="flex items-center gap-2">
                <Button disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
                Page {page} of {pages}
                <Button disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</Button>
              </span>
            )}
          </div>
          <Panel className="mt-6"><div className="p-4"><ImportContacts /></div></Panel>
        </div>
        <div className="space-y-6">
          <Personas />
          <FindingSettings />
        </div>
      </div>
    </>
  );
}

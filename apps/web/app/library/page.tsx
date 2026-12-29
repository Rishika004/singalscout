"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import clsx from "clsx";
import { api, type CatalogEntry, type Definition, type Icp, type Kind, type SignalTest } from "@/lib/api";
import { Button, ErrorNote, EvidenceText, Input, KIND_LABEL, PageHead, Panel, SourceLink, TechTag } from "@/components/ui";

const KINDS: Kind[] = ["target", "integrates_with", "disqualify"];
const KIND_HELP: Record<Kind, string> = {
  target: "Points for each account that runs it.",
  integrates_with: "A one-off bonus if an account runs any of these.",
  disqualify: "A penalty that sinks the account's score.",
};

function TestBox() {
  const [domain, setDomain] = useState("");
  const [all, setAll] = useState(false);
  const t = useMutation({
    mutationFn: () => api<SignalTest>("/api/signals/test", { method: "POST", json: { domain, all_signatures: all } }),
  });
  const r = t.data;
  const okPages = r?.pages.filter((p) => p.status_code && p.status_code < 400).length ?? 0;
  return (
    <Panel title="Test a domain">
      <form className="flex flex-wrap items-center gap-2 px-4 pt-3" onSubmit={(e) => { e.preventDefault(); if (domain.trim()) t.mutate(); }}>
        <Input value={domain} onChange={(e) => setDomain(e.target.value)} placeholder="acme.com" aria-label="Domain to test" className="w-64" />
        <Button type="submit" variant="primary" disabled={!domain.trim() || t.isPending}>{t.isPending ? "Reading the site…" : "Test"}</Button>
        <label className="flex items-center gap-1.5 text-sm text-ink-soft">
          <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
          Check every built-in technology, not just my library
        </label>
      </form>
      <p className="px-4 pb-3 pt-1.5 text-xs text-ink-muted">Reads the site and its DNS now. Nothing is saved.</p>
      <div className="px-4"><ErrorNote error={t.error} /></div>
      {r && (
        <div className="border-t border-rule">
          <p className="px-4 py-2.5 text-sm text-ink-soft">
            {r.signals.length ? `${r.signals.length} found on ${r.domain}` : `Nothing from ${all ? "the catalog" : "your library"} found on ${r.domain}`}.
            <span className="text-ink-muted"> Read {okPages} of {r.pages.length} pages, {r.mx.length} MX and {r.txt.length} TXT records.
              {r.robots_blocked.length > 0 && ` robots.txt blocked ${r.robots_blocked.length}.`}</span>
          </p>
          <ul className="divide-y divide-rule border-t border-rule">
            {r.signals.map((s) => (
              <li key={s.technology} className="px-4 py-2.5">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <span className="font-medium">{s.technology} <span className="text-xs font-normal text-ink-muted">{s.category}</span></span>
                  <SourceLink source={s.source} />
                </div>
                <EvidenceText className="mt-1" text={s.evidence} match={s.match} />
              </li>
            ))}
          </ul>
          {r.errors.length > 0 && <p className="border-t border-rule px-4 py-2 text-xs text-disqualify">{r.errors.join("; ")}</p>}
        </div>
      )}
    </Panel>
  );
}

function AddDefinition({ catalog, onDone }: { catalog: CatalogEntry[]; onDone: () => void }) {
  const qc = useQueryClient();
  const [tech, setTech] = useState("");
  const [kind, setKind] = useState<Kind>("target");
  const [weight, setWeight] = useState(10);
  const [pattern, setPattern] = useState("");
  const known = catalog.find((c) => c.technology.toLowerCase() === tech.trim().toLowerCase());
  const add = useMutation({
    mutationFn: () => api<Definition>("/api/signals/definitions", {
      method: "POST",
      json: { technology: known?.technology ?? tech.trim(), category: known?.category ?? "custom", kind,
              weight: kind === "target" ? weight : 0,
              patterns_json: pattern.trim() ? { html: [pattern.trim()] } : {} },
    }),
    onSuccess: () => { qc.invalidateQueries(); onDone(); },
  });
  return (
    <form className="grid gap-3 border-b border-rule bg-mist/50 px-4 py-3 sm:grid-cols-[1fr_auto_auto]"
      onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
      <div className="space-y-1">
        <label htmlFor="tech" className="text-sm font-medium">Technology</label>
        <Input id="tech" list="catalog" value={tech} onChange={(e) => setTech(e.target.value)} placeholder="Start typing, e.g. Pipedrive" className="w-full" required />
        <datalist id="catalog">{catalog.filter((c) => !c.in_library).map((c) => <option key={c.technology} value={c.technology} />)}</datalist>
        {tech.trim() && !known && (
          <div className="space-y-1 pt-1">
            <label htmlFor="pattern" className="text-xs text-ink-soft">Not built in. Give a regex to find it in page HTML:</label>
            <Input id="pattern" value={pattern} onChange={(e) => setPattern(e.target.value)} placeholder="cdn\.example\.com/widget\.js" className="w-full font-mono text-xs" required />
          </div>
        )}
      </div>
      <div className="space-y-1">
        <label htmlFor="kind" className="text-sm font-medium">Counts as</label>
        <select id="kind" value={kind} onChange={(e) => setKind(e.target.value as Kind)} className="block rounded-md border border-rule bg-paper px-2 py-1.5 text-sm">
          {KINDS.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
        </select>
      </div>
      <div className="space-y-1">
        <label htmlFor="weight" className="text-sm font-medium">Points</label>
        <Input id="weight" type="number" value={kind === "target" ? weight : ""} disabled={kind !== "target"}
          onChange={(e) => setWeight(Number(e.target.value))} className="block w-20" placeholder="set in ICP" />
      </div>
      <div className="flex items-center gap-2 sm:col-span-3">
        <Button type="submit" variant="primary" disabled={add.isPending}>Add to library</Button>
        <Button type="button" variant="ghost" onClick={onDone}>Cancel</Button>
        <span className="text-xs text-ink-muted">Every account is rescored as soon as the library changes.</span>
      </div>
      <div className="sm:col-span-3"><ErrorNote error={add.error} /></div>
    </form>
  );
}

function DefinitionRow({ d }: { d: Definition }) {
  const qc = useQueryClient();
  const [weight, setWeight] = useState(d.weight);
  const save = useMutation({
    mutationFn: (w: number) => api<Definition>(`/api/signals/definitions/${d.id}`, {
      method: "PUT", json: { technology: d.technology, category: d.category, kind: d.kind, weight: w, patterns_json: d.patterns_json } }),
    onSuccess: () => qc.invalidateQueries(),
  });
  const del = useMutation({
    mutationFn: () => api(`/api/signals/definitions/${d.id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries(),
  });
  return (
    <li className="grid grid-cols-[1fr_6rem_auto] items-center gap-3 px-4 py-2">
      <span>
        <span className="font-medium">{d.technology}</span>
        <span className="ml-2 text-xs text-ink-muted">{d.builtin ? d.category : "custom pattern"}</span>
      </span>
      {d.kind === "target" ? (
        <span className="flex items-center gap-1">
          <span className="text-ink-muted">+</span>
          <Input type="number" value={weight} aria-label={`Points for ${d.technology}`} className="w-16 py-1 text-right"
            onChange={(e) => setWeight(Number(e.target.value))}
            onBlur={() => { if (weight !== d.weight) save.mutate(weight); }} />
        </span>
      ) : <span />}
      <Button variant="danger" className="px-2" disabled={del.isPending} onClick={() => del.mutate()} aria-label={`Remove ${d.technology}`}>Remove</Button>
      {(save.error || del.error) && <div className="col-span-3"><ErrorNote error={save.error || del.error} /></div>}
    </li>
  );
}

export default function LibraryPage() {
  const [adding, setAdding] = useState(false);
  const defs = useQuery({ queryKey: ["definitions"], queryFn: () => api<Definition[]>("/api/signals/definitions") });
  const catalog = useQuery({ queryKey: ["catalog"], queryFn: () => api<CatalogEntry[]>("/api/signals/catalog") });
  const icp = useQuery({ queryKey: ["icp"], queryFn: () => api<Icp>("/api/icp") });

  return (
    <>
      <PageHead title="Signal library"
        sub="The tools SignalScout looks for, and what each one is worth to you. Test any domain before you rely on a signal." />
      <TestBox />

      <Panel className="mt-6" title="What you're looking for"
        action={!adding && <Button variant="primary" onClick={() => setAdding(true)}>Add a technology</Button>}>
        {adding && <AddDefinition catalog={catalog.data ?? []} onDone={() => setAdding(false)} />}
        <ErrorNote error={defs.error} />
        <div className="grid divide-y divide-rule lg:grid-cols-3 lg:divide-x lg:divide-y-0">
          {KINDS.map((k) => {
            const rows = (defs.data ?? []).filter((d) => d.kind === k);
            return (
              <div key={k}>
                <h3 className="px-4 pb-1 pt-3 text-sm font-semibold"><TechTag name={KIND_LABEL[k]} kind={k} /></h3>
                <p className="px-4 pb-2 text-xs text-ink-muted">
                  {KIND_HELP[k]}
                  {k === "integrates_with" && icp.data && ` Currently +${icp.data.integration_bonus}.`}
                  {k === "disqualify" && icp.data && ` Currently −${icp.data.disqualify_penalty}.`}
                </p>
                <ul className={clsx("divide-y divide-rule border-t border-rule")}>
                  {rows.map((d) => <DefinitionRow key={d.id} d={d} />)}
                  {!rows.length && <li className="px-4 py-3 text-sm text-ink-muted">None yet.</li>}
                </ul>
              </div>
            );
          })}
        </div>
      </Panel>

      {icp.data && (
        <Panel className="mt-6" title="How accounts are scored">
          <pre className="whitespace-pre-wrap px-4 py-3 font-mono text-xs leading-5 text-ink-soft">{icp.data.formula}</pre>
        </Panel>
      )}
    </>
  );
}

"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type LlmStatus, type ProviderInfo } from "@/lib/api";
import { Button, ErrorNote, Input, PageHead, Panel } from "@/components/ui";
import { MailboxPanel } from "@/components/mailboxes";

type CrmStatus = { provider: string; details: { portal_id?: number; ui_domain?: string } };
type Integration = { id: string; kind: string; provider: string };

const ABOUT: Record<string, string> = {
  apollo: "Searching is free; revealing a person's work email costs 1 credit.",
  pdl: "1 credit for every person returned.",
  zerobounce: "Confirms a mailbox exists. 1 credit per check; unknown results are free.",
  neverbounce: "Confirms a mailbox exists. 1 credit per check.",
};

function KeyForm({ p }: { p: ProviderInfo }) {
  const qc = useQueryClient();
  const [key, setKey] = useState("");
  const connect = useMutation({
    mutationFn: () => api(`/api/integrations/providers/${p.provider}`, { method: "POST", json: { api_key: key.trim() } }),
    onSuccess: () => { setKey(""); qc.invalidateQueries(); },
  });
  const disconnect = useMutation({
    mutationFn: () => api(`/api/integrations/${p.integration_id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries(),
  });
  return (
    <li className="px-4 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="font-medium">{p.label}</span>
        {p.connected
          ? <span className="text-xs font-medium text-target">Connected{p.details.validated ? ", key checked" : ""}</span>
          : <span className="text-xs text-ink-muted">Not connected</span>}
      </div>
      <p className="text-xs text-ink-muted">{ABOUT[p.provider]}</p>
      {p.connected ? (
        <Button variant="danger" className="mt-2 px-2" disabled={disconnect.isPending} onClick={() => disconnect.mutate()}>Disconnect</Button>
      ) : (
        <form className="mt-2 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); if (key.trim()) connect.mutate(); }}>
          <Input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)}
            placeholder="API key" aria-label={`${p.label} API key`} className="w-72" />
          <Button type="submit" variant="primary" disabled={!key.trim() || connect.isPending}>{connect.isPending ? "Checking…" : "Connect"}</Button>
        </form>
      )}
      <div className="mt-2"><ErrorNote error={connect.error || disconnect.error} /></div>
    </li>
  );
}

function DisconnectCrm({ id }: { id: string }) {
  const qc = useQueryClient();
  const [sure, setSure] = useState(false);
  const del = useMutation({
    mutationFn: () => api(`/api/integrations/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries(),
  });
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-ink-muted">
      {sure ? (
        <>
          <span>Stop syncing to HubSpot? Data already there stays; SignalScout uses the built-in CRM.</span>
          <Button variant="danger" className="px-2" disabled={del.isPending} onClick={() => del.mutate()}>Disconnect HubSpot</Button>
          <Button variant="ghost" className="px-2" onClick={() => setSure(false)}>Cancel</Button>
        </>
      ) : <Button variant="ghost" className="px-2" onClick={() => setSure(true)}>Disconnect</Button>}
      <ErrorNote error={del.error} />
    </div>
  );
}

function LlmPanel() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["llm"], queryFn: () => api<LlmStatus>("/api/integrations/llm") });
  const [provider, setProvider] = useState("gemini");
  const [key, setKey] = useState("");
  const [model, setModel] = useState("");
  const [base, setBase] = useState("");
  const connect = useMutation({
    mutationFn: () => api<LlmStatus>("/api/integrations/llm", { method: "POST",
      json: { provider, api_key: key.trim() || null, model: model.trim() || null, base_url: base.trim() || null } }),
    onSuccess: () => { setKey(""); qc.invalidateQueries(); },
  });
  const disconnect = useMutation({
    mutationFn: (id: string) => api(`/api/integrations/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries(),
  });
  const s = q.data;
  const p = s?.providers.find((x) => x.provider === provider);
  const select = "rounded-md border border-rule bg-paper px-2 py-1.5 text-sm";
  return (
    <Panel title="AI writer">
      <div className="space-y-2 px-4 py-3 text-sm">
        {!s ? <p className="text-ink-muted">Loading…</p> : s.connected ? (
          <>
            <p>Drafts are written by <span className="font-medium">{s.model}</span> ({s.provider}){s.source === "env" ? ", set in .env" : ""}.</p>
            <p className="text-xs text-ink-muted">Every draft is fact-checked. If it fails three times, the template writes it instead.</p>
            {s.integration_id && <Button variant="danger" className="px-2" onClick={() => disconnect.mutate(s.integration_id!)}>Disconnect</Button>}
          </>
        ) : (
          <>
            <p className="text-ink-soft">Not connected: drafts are written from templates, using only your facts. That’s free.</p>
            <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); connect.mutate(); }}>
              <select aria-label="AI provider" value={provider} onChange={(e) => { setProvider(e.target.value); setModel(""); }} className={select}>
                {s.providers.map((x) => <option key={x.provider} value={x.provider}>{x.label}</option>)}
              </select>
              {p?.needs_key && <Input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder="API key" aria-label="AI provider API key" className="w-60" />}
              <Input value={model} onChange={(e) => setModel(e.target.value)} placeholder={p?.default_model || "model"} aria-label="Model" className="w-48" />
              {p?.needs_base_url && <Input value={base} onChange={(e) => setBase(e.target.value)} placeholder="https://…/v1/" aria-label="Base URL" className="w-60" />}
              <Button type="submit" variant="primary" disabled={connect.isPending || (p?.needs_key && !key.trim())}>{connect.isPending ? "Checking…" : "Connect"}</Button>
            </form>
            <p className="text-xs text-ink-muted">Connecting only lists the provider’s models; it doesn’t generate anything.</p>
          </>
        )}
        <ErrorNote error={connect.error || disconnect.error} />
      </div>
    </Panel>
  );
}

export default function IntegrationsPage() {
  const providers = useQuery({ queryKey: ["providers"], queryFn: () => api<ProviderInfo[]>("/api/integrations/providers") });
  const crm = useQuery({ queryKey: ["crm"], queryFn: () => api<CrmStatus>("/api/integrations/crm") });
  const all = useQuery({ queryKey: ["integrations"], queryFn: () => api<Integration[]>("/api/integrations") });
  const hubspot = all.data?.find((i) => i.provider === "hubspot");
  const group = (kind: string) => providers.data?.filter((p) => p.kind === kind) ?? [];
  return (
    <>
      <PageHead title="Integrations" sub="Keys are stored encrypted and never shown again. Connecting a mailbox sends nothing; approved sequences go out only from a mailbox you’ve started." />
      <div className="grid gap-6 lg:grid-cols-2">
        <MailboxPanel />
        <Panel title="CRM">
          <div className="px-4 py-3 text-sm">
            {!crm.data ? <p className="text-ink-muted">Loading…</p> : crm.data.provider === "hubspot" ? (
              <p>Syncing to <span className="font-medium">HubSpot</span> (portal {crm.data.details.portal_id}).
                Companies get the technographic fields and an evidence note; new contacts are added and associated.</p>
            ) : (
              <p>Using the built-in CRM. Connect HubSpot from the command line:
                <code className="mt-1 block font-mono text-xs">docker compose exec api python -m core.cli connect-hubspot</code></p>
            )}
            {hubspot && <DisconnectCrm id={hubspot.id} />}
          </div>
        </Panel>
        <Panel title="Contact data">
          <ErrorNote error={providers.error} />
          <ul className="divide-y divide-rule">{group("contacts").map((p) => <KeyForm key={p.provider} p={p} />)}</ul>
          <p className="border-t border-rule px-4 py-2 text-xs text-ink-muted">When both are connected, Apollo is asked first.</p>
        </Panel>
        <LlmPanel />
        <Panel title="Email verification">
          <ul className="divide-y divide-rule">{group("verify").map((p) => <KeyForm key={p.provider} p={p} />)}</ul>
          <p className="border-t border-rule px-4 py-2 text-xs text-ink-muted">
            Without one, SignalScout checks syntax and that the domain receives mail, and marks the address unconfirmed.
          </p>
        </Panel>
      </div>
    </>
  );
}

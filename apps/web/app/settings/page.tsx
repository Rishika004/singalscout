"use client";

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ago, api, type OutreachSettings, type Suppression } from "@/lib/api";
import { Button, ErrorNote, Input, PageHead, Panel } from "@/components/ui";

function Field({ id, label, help, children }: { id: string; label: string; help?: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="text-sm font-medium">{label}</label>
      {children}
      {help && <p className="text-xs text-ink-muted">{help}</p>}
    </div>
  );
}

export default function SettingsPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["outreach-settings"], queryFn: () => api<OutreachSettings>("/api/outreach-settings") });
  const [s, setS] = useState<OutreachSettings | null>(null);
  useEffect(() => { if (q.data) setS(q.data); }, [q.data]);
  const save = useMutation({
    mutationFn: (v: OutreachSettings) => api<OutreachSettings>("/api/outreach-settings", { method: "PUT", json: v }),
    onSuccess: (v) => { qc.setQueryData(["outreach-settings"], v); setS(v); },
  });
  if (!s) return <><PageHead title="Settings" /><ErrorNote error={q.error} /></>;
  const dirty = JSON.stringify(s) !== JSON.stringify(q.data);
  const text = (k: keyof OutreachSettings) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setS({ ...s, [k]: e.target.value });
  const proofs = s.proof_points;

  return (
    <>
      <PageHead title="Settings" sub="What drafts may say about you. Anything not written here, or found by research, can't appear in a message." />
      <form className="grid gap-6 lg:grid-cols-2" onSubmit={(e) => { e.preventDefault(); save.mutate(s); }}>
        <Panel title="You">
          <div className="grid gap-3 px-4 py-3 sm:grid-cols-2">
            <Field id="sn" label="Your name"><Input id="sn" value={s.sender_name} onChange={text("sender_name")} className="w-full" /></Field>
            <Field id="st" label="Your title"><Input id="st" value={s.sender_title} onChange={text("sender_title")} className="w-full" /></Field>
            <Field id="sc" label="Company"><Input id="sc" value={s.sender_company} onChange={text("sender_company")} className="w-full" /></Field>
            <Field id="sw" label="Website"><Input id="sw" type="url" value={s.website} onChange={text("website")} placeholder="https://" className="w-full" /></Field>
            <div className="sm:col-span-2">
              <Field id="bl" label="Booking link" help="The only link a draft may include.">
                <Input id="bl" type="url" value={s.booking_link} onChange={text("booking_link")} placeholder="https://cal.com/you/15min" className="w-full" />
              </Field>
            </div>
            <div className="sm:col-span-2">
              <Field id="pa" label="Postal address" help="Added under every email with the unsubscribe link, as anti-spam laws require. Real mailboxes can’t send without it.">
                <textarea id="pa" value={s.postal_address} onChange={text("postal_address")} rows={2} maxLength={400}
                  placeholder="Company name, street, city, postcode, country"
                  className="w-full rounded-md border border-rule bg-paper px-2.5 py-1.5 text-sm focus:border-ink-muted focus:outline-none" />
              </Field>
            </div>
          </div>
        </Panel>

        <Panel title="Your offer">
          <div className="space-y-3 px-4 py-3">
            <Field id="vp" label="What you do, in one sentence" help="Cited as a fact, with your website as its source. Example: We sync HubSpot lists to your ad audiences every hour.">
              <textarea id="vp" value={s.value_prop} onChange={text("value_prop")} rows={2} maxLength={300}
                className="w-full rounded-md border border-rule bg-paper px-2.5 py-1.5 text-sm focus:border-ink-muted focus:outline-none" />
            </Field>
            <fieldset className="space-y-2">
              <legend className="text-sm font-medium">Proof points</legend>
              <p className="text-xs text-ink-muted">A result you can show, with the page that shows it. Drafts quote these word for word.</p>
              {proofs.map((p, i) => (
                <div key={i} className="grid gap-2 rounded-md bg-mist/60 p-2 sm:grid-cols-[1fr_14rem_auto]">
                  <Input value={p.text} aria-label={`Proof point ${i + 1}`} placeholder="Lumen cut ad spend by 18% in two months."
                    onChange={(e) => setS({ ...s, proof_points: proofs.map((x, j) => j === i ? { ...x, text: e.target.value } : x) })} />
                  <Input type="url" value={p.source_url} aria-label={`Source for proof point ${i + 1}`} placeholder="https://… case study"
                    onChange={(e) => setS({ ...s, proof_points: proofs.map((x, j) => j === i ? { ...x, source_url: e.target.value } : x) })} />
                  <Button type="button" variant="danger" aria-label={`Remove proof point ${i + 1}`}
                    onClick={() => setS({ ...s, proof_points: proofs.filter((_, j) => j !== i) })}>Remove</Button>
                </div>
              ))}
              {proofs.length < 10 && (
                <Button type="button" onClick={() => setS({ ...s, proof_points: [...proofs, { text: "", source_url: "" }] })}>Add proof point</Button>
              )}
            </fieldset>
          </div>
        </Panel>

        <Panel title="Approval" className="lg:col-span-2">
          <div className="space-y-3 px-4 py-3 text-sm">
            <label className="flex items-start gap-2">
              <input type="radio" name="am" className="mt-1" checked={s.approval_mode === "manual"} onChange={() => setS({ ...s, approval_mode: "manual" })} />
              <span>Every sequence waits for me in the approval queue <span className="text-ink-muted">(recommended)</span></span>
            </label>
            <label className="flex items-start gap-2">
              <input type="radio" name="am" className="mt-1" checked={s.approval_mode === "auto_above_score"}
                onChange={() => setS({ ...s, approval_mode: "auto_above_score", auto_score: s.auto_score ?? 60 })} />
              <span>Approve automatically when the account scores
                <Input type="number" min={0} value={s.auto_score ?? ""} disabled={s.approval_mode !== "auto_above_score"} aria-label="Auto-approve score"
                  onChange={(e) => setS({ ...s, auto_score: e.target.value === "" ? null : Number(e.target.value) })} className="mx-1.5 w-16 py-0.5 text-right" />
                or more and the draft passed every check</span>
            </label>
            <label className="flex items-start gap-2 border-t border-rule pt-3">
              <input type="checkbox" className="mt-1" checked={s.auto_draft} onChange={(e) => setS({ ...s, auto_draft: e.target.checked })} />
              <span>Draft outreach automatically after contacts are found
                <span className="block text-xs text-ink-muted">Off by default. With an AI writer connected, each draft uses a few cents of its credits.</span></span>
            </label>
          </div>
        </Panel>

        <div className="flex items-center gap-3 lg:col-span-2">
          <Button type="submit" variant="primary" disabled={!dirty || save.isPending}>Save settings</Button>
          {save.isSuccess && !dirty && <span className="text-sm text-target">Saved. New drafts use these facts.</span>}
          <ErrorNote error={save.error} />
        </div>
      </form>
      <DoNotContact />
    </>
  );
}

const REASON: Record<string, string> = { manual: "Added by you", unsubscribed: "Unsubscribed", bounced: "Bounced" };

function DoNotContact() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["suppressions"], queryFn: () => api<Suppression[]>("/api/suppressions") });
  const [value, setValue] = useState("");
  const add = useMutation({
    mutationFn: () => api<Suppression>("/api/suppressions", { method: "POST", json: { value } }),
    onSuccess: () => { setValue(""); qc.invalidateQueries(); },
  });
  const remove = useMutation({
    mutationFn: (v: string) => api(`/api/suppressions/${encodeURIComponent(v)}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["suppressions"] }),
  });
  const rows = q.data ?? [];
  return (
    <Panel title="Do not contact" className="mt-6">
      <div className="space-y-3 px-4 py-3 text-sm">
        <p className="text-ink-soft">Nobody on this list is ever emailed. Unsubscribes and bounces are added automatically and can’t be removed; adding a person or domain stops their running sequences.</p>
        <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
          <Input value={value} onChange={(e) => setValue(e.target.value)} placeholder="name@company.com or company.com" aria-label="Email or domain" className="w-72" />
          <Button type="submit" disabled={!value.trim() || add.isPending}>Add</Button>
        </form>
        <ErrorNote error={add.error || remove.error || q.error} />
        {rows.length > 0 && (
          <ul className="divide-y divide-rule rounded-md border border-rule">
            {rows.map((r) => (
              <li key={r.value} className="flex items-center justify-between gap-3 px-3 py-1.5">
                <span className="font-mono text-xs">{r.value}</span>
                <span className="flex items-center gap-2 text-xs text-ink-muted">{REASON[r.reason] ?? r.reason}, {ago(r.created_at)}
                  {r.reason === "manual" && <Button variant="ghost" className="px-2 py-0.5" onClick={() => remove.mutate(r.value)}>Remove</Button>}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Panel>
  );
}

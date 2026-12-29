"use client";

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import clsx from "clsx";
import { api, ago, when, type DnsItem, type Mailbox, type MailboxOptions } from "@/lib/api";
import { Button, ErrorNote, Input, Panel } from "@/components/ui";

type Way = "local" | "gmail" | "outlook" | "smtp";
const WAYS: { id: Way; label: string }[] = [
  { id: "local", label: "Test outbox" },
  { id: "gmail", label: "Google" },
  { id: "outlook", label: "Microsoft" },
  { id: "smtp", label: "Other (SMTP + IMAP)" },
];
const select = "rounded-md border border-rule bg-paper px-2 py-1.5 text-sm";
const browserTz = () => (typeof Intl !== "undefined" ? Intl.DateTimeFormat().resolvedOptions().timeZone : "UTC");

function DnsLine({ name, item }: { name: string; item?: DnsItem }) {
  if (!item) return null;
  const mark = item.ok === true ? "✓" : item.ok === false ? "✕" : "?";
  return (
    <li className="flex gap-1.5">
      <span aria-hidden className={clsx("w-3 font-semibold", item.ok === true ? "text-target" : item.ok === false ? "text-disqualify" : "text-fresh")}>{mark}</span>
      <span><span className="font-medium">{name}</span> <span className="text-ink-muted">{item.text}</span></span>
    </li>
  );
}

function hour(h: number) {
  return h === 24 ? "midnight" : new Date(2000, 0, 1, h).toLocaleTimeString(undefined, { hour: "numeric" });
}

function Limits({ mb, onDone }: { mb: Mailbox; onDone: () => void }) {
  const qc = useQueryClient();
  const [v, setV] = useState({ daily_cap: mb.daily_cap, warmup: mb.warmup, window_start: mb.window_start, window_end: mb.window_end,
    timezone: mb.timezone, weekdays_only: mb.weekdays_only, min_gap_s: mb.min_gap_s, max_gap_s: mb.max_gap_s });
  const save = useMutation({
    mutationFn: () => api<Mailbox>(`/api/mailboxes/${mb.id}`, { method: "PATCH", json: v }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["mailboxes"] }); onDone(); },
  });
  const num = (k: keyof typeof v) => (e: React.ChangeEvent<HTMLInputElement>) => setV({ ...v, [k]: Number(e.target.value) });
  return (
    <form className="mt-3 grid gap-3 rounded-md bg-mist/60 p-3 text-sm sm:grid-cols-2" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <label className="space-y-1"><span className="block font-medium">Emails a day, at most</span>
        <Input type="number" min={1} max={500} value={v.daily_cap} onChange={num("daily_cap")} className="w-24" /></label>
      <label className="flex items-start gap-2 self-end"><input type="checkbox" checked={v.warmup} onChange={(e) => setV({ ...v, warmup: e.target.checked })} className="mt-1" />
        <span>Warm up: start at 10 a day, add 5 each day</span></label>
      <fieldset className="space-y-1"><legend className="font-medium">Sending hours</legend>
        <span className="flex items-center gap-2">
          <Input type="number" min={0} max={23} value={v.window_start} onChange={num("window_start")} aria-label="Start hour" className="w-16" />
          to <Input type="number" min={1} max={24} value={v.window_end} onChange={num("window_end")} aria-label="End hour" className="w-16" />
        </span></fieldset>
      <label className="space-y-1"><span className="block font-medium">Time zone</span>
        <Input value={v.timezone} onChange={(e) => setV({ ...v, timezone: e.target.value })} className="w-48" /></label>
      <label className="flex items-center gap-2"><input type="checkbox" checked={v.weekdays_only} onChange={(e) => setV({ ...v, weekdays_only: e.target.checked })} />Weekdays only</label>
      <fieldset className="space-y-1"><legend className="font-medium">Gap between emails (seconds)</legend>
        <span className="flex items-center gap-2">
          <Input type="number" min={5} value={v.min_gap_s} onChange={num("min_gap_s")} aria-label="Shortest gap" className="w-20" />
          to <Input type="number" min={5} value={v.max_gap_s} onChange={num("max_gap_s")} aria-label="Longest gap" className="w-20" />
        </span></fieldset>
      <div className="flex items-center gap-2 sm:col-span-2">
        <Button type="submit" variant="primary" disabled={save.isPending}>Save limits</Button>
        <Button type="button" variant="ghost" onClick={onDone}>Cancel</Button>
      </div>
      <div className="sm:col-span-2"><ErrorNote error={save.error} /></div>
    </form>
  );
}

function MailboxRow({ mb, opts }: { mb: Mailbox; opts?: MailboxOptions }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const done = () => qc.invalidateQueries({ queryKey: ["mailboxes"] });
  const pause = useMutation({ mutationFn: (paused: boolean) => api(`/api/mailboxes/${mb.id}`, { method: "PATCH", json: { paused } }), onSuccess: done });
  const check = useMutation({ mutationFn: () => api(`/api/mailboxes/${mb.id}/check`, { method: "POST" }), onSuccess: done });
  const poll = useMutation({ mutationFn: () => api(`/api/mailboxes/${mb.id}/poll`, { method: "POST" }) });
  const remove = useMutation({ mutationFn: () => api(`/api/mailboxes/${mb.id}`, { method: "DELETE" }), onSuccess: () => qc.invalidateQueries() });
  const test = mb.provider === "local";
  const others = mb.blockers.filter((b) => !b.startsWith("not started") && !b.startsWith("paused"));
  return (
    <li className="px-4 py-3 text-sm">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p><span className="font-mono">{mb.address}</span> <span className="text-ink-muted">{mb.provider_label}{mb.display_name ? `, signs as ${mb.display_name}` : ""}</span></p>
          {test && <p className="mt-0.5 text-ink-soft">Nothing is delivered: every email is caught on this computer. <a href={opts?.test_outbox_url} target="_blank" rel="noreferrer" className="text-integrates underline-offset-2 hover:underline">Open the test inbox</a></p>}
          <p className="mt-1">
            {mb.paused ? <span className="text-fresh">{mb.pause_reason ?? "Paused"}</span>
              : others.length ? <span className="text-fresh">Can’t send: {others[0]}</span>
              : <span className="text-target">Sending: {mb.sent_today} of {mb.allowed_today} today{mb.live_sequences ? `, ${mb.live_sequences} running` : ""}{mb.next_send_at ? `. Next email from ${when(mb.next_send_at)}` : ""}</span>}
          </p>
          <p className="mt-0.5 text-xs text-ink-muted">
            {test ? "Any hour, any day." : `${hour(mb.window_start)} to ${hour(mb.window_end)}${mb.weekdays_only ? " on weekdays" : ""} (${mb.timezone}), ${mb.min_gap_s}–${mb.max_gap_s} s apart, up to ${mb.daily_cap} a day${mb.warmup ? " after warm-up" : ""}.`}
            {" "}{mb.reads_replies ? `Replies are read${mb.last_polled_at ? `, last ${ago(mb.last_polled_at)}` : ""}.` : "Replies aren’t read: add the IMAP server to track them."}
          </p>
          {mb.status === "error" && <p className="mt-1 text-disqualify">{mb.last_error}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {mb.paused
            ? <Button variant="primary" disabled={pause.isPending || others.length > 0} title={others[0]} onClick={() => pause.mutate(false)}>Start sending</Button>
            : <Button disabled={pause.isPending} onClick={() => pause.mutate(true)}>Pause</Button>}
          {!test && <Button variant="ghost" onClick={() => setEditing((e) => !e)}>Limits</Button>}
          <Button variant="ghost" disabled={check.isPending} onClick={() => check.mutate()}>{check.isPending ? "Checking…" : "Check"}</Button>
          {mb.reads_replies && <Button variant="ghost" disabled={poll.isPending} onClick={() => poll.mutate()}>{poll.isSuccess ? "Reading…" : "Read replies"}</Button>}
          <Button variant="danger" disabled={remove.isPending} onClick={() => { if (confirm(`Remove ${mb.address}? Sequences that already started on it will wait.`)) remove.mutate(); }}>Remove</Button>
        </div>
      </div>
      {!mb.dns.skipped && (mb.dns.spf || mb.dns.note) && (
        <ul className="mt-2 grid gap-0.5 text-xs sm:grid-cols-3">
          <DnsLine name="SPF" item={mb.dns.spf} /><DnsLine name="DKIM" item={mb.dns.dkim} /><DnsLine name="DMARC" item={mb.dns.dmarc} />
          {mb.dns.note && <li className="text-ink-muted sm:col-span-3">{mb.dns.note}</li>}
        </ul>
      )}
      {editing && <Limits mb={mb} onDone={() => setEditing(false)} />}
      <ErrorNote error={pause.error || check.error || remove.error || poll.error} />
    </li>
  );
}

function Connect({ opts, onDone }: { opts: MailboxOptions; onDone: () => void }) {
  const qc = useQueryClient();
  const [way, setWay] = useState<Way>("local");
  const [f, setF] = useState({ address: "", display_name: "", password: "", preset: "gmail", smtp_host: "smtp.gmail.com", smtp_port: 465,
    security: "ssl", imap_host: "imap.gmail.com", imap_port: 993 });
  const create = useMutation({
    mutationFn: () => api<Mailbox>("/api/mailboxes", { method: "POST", json: way === "local"
      ? { provider: "local", address: f.address, display_name: f.display_name, timezone: browserTz() }
      : { provider: "smtp", address: f.address, display_name: f.display_name, timezone: browserTz(), password: f.password,
          smtp_host: f.smtp_host, smtp_port: f.smtp_port, security: f.security, imap_host: f.imap_host || null, imap_port: f.imap_port } }),
    onSuccess: () => { qc.invalidateQueries(); onDone(); },
  });
  const oauth = useMutation({
    mutationFn: (p: "gmail" | "outlook") => api<{ url: string }>(`/api/mailboxes/oauth/${p}/start`, { method: "POST", json: { timezone: browserTz() } }),
    onSuccess: (r) => { window.location.href = r.url; },
  });
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setF({ ...f, [k]: e.target.value });
  const preset = (id: string) => {
    const p = opts.smtp_presets.find((x) => x.id === id);
    setF({ ...f, preset: id, ...(p ? { smtp_host: p.smtp_host, smtp_port: p.smtp_port, security: p.security, imap_host: p.imap_host, imap_port: p.imap_port } : {}) });
  };
  const oauthWay = way === "gmail" || way === "outlook";
  const configured = way === "gmail" ? opts.google : opts.microsoft;
  const env = way === "gmail" ? "GOOGLE" : "MICROSOFT";
  return (
    <div className="space-y-3 border-t border-rule px-4 py-3 text-sm">
      <div role="radiogroup" aria-label="How to connect" className="flex flex-wrap gap-1">
        {WAYS.map((w) => (
          <button key={w.id} type="button" role="radio" aria-checked={way === w.id} onClick={() => setWay(w.id)}
            className={clsx("rounded-md px-2.5 py-1", way === w.id ? "bg-ink text-paper" : "text-ink-soft hover:bg-mist")}>{w.label}</button>
        ))}
      </div>
      {way === "local" && <p className="text-ink-soft">Try the whole flow safely: emails go to a test inbox on this computer and never reach anyone. You can reply to them there to see reply tracking work.</p>}
      {way === "smtp" && <p className="text-ink-soft">Any mailbox with SMTP and IMAP. For Gmail, turn on 2-step verification and create an app password; your normal password won’t work. Microsoft mailboxes: use Microsoft above.</p>}
      {oauthWay && (configured ? (
        <div className="space-y-2">
          <p className="text-ink-soft">You’ll sign in with {way === "gmail" ? "Google" : "Microsoft"} and allow SignalScout to send mail and read your inbox for replies. Only replies to your sequences are kept.</p>
          <Button variant="primary" disabled={oauth.isPending} onClick={() => oauth.mutate(way)}>{oauth.isPending ? "Opening…" : `Connect ${way === "gmail" ? "Google" : "Microsoft"}`}</Button>
        </div>
      ) : (
        <div className="space-y-1 text-ink-soft">
          <p>This needs your own {way === "gmail" ? "Google Cloud" : "Microsoft Entra"} OAuth app. Add <code className="font-mono text-xs">{env}_CLIENT_ID</code> and <code className="font-mono text-xs">{env}_CLIENT_SECRET</code> to <code className="font-mono text-xs">.env</code>, then restart.</p>
          <p className="text-xs text-ink-muted">Redirect URI to register: <code className="font-mono">{opts.redirect_uri}</code></p>
        </div>
      ))}
      {(way === "local" || way === "smtp") && (
        <form className="grid gap-2 sm:grid-cols-2" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
          <Input type="email" required value={f.address} onChange={set("address")} placeholder={way === "local" ? "you@yourcompany.test" : "you@yourcompany.com"} aria-label="Email address" />
          <Input value={f.display_name} onChange={set("display_name")} placeholder="Name people see (optional)" aria-label="Display name" />
          {way === "smtp" && (
            <>
              <select aria-label="Mail provider" value={f.preset} onChange={(e) => preset(e.target.value)} className={select}>
                {opts.smtp_presets.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
                <option value="custom">Another server</option>
              </select>
              <Input type="password" required autoComplete="off" value={f.password} onChange={set("password")} placeholder="App password" aria-label="Password" />
              <span className="flex gap-2"><Input value={f.smtp_host} onChange={set("smtp_host")} aria-label="SMTP server" placeholder="smtp.example.com" className="min-w-0 flex-1" />
                <Input type="number" value={f.smtp_port} onChange={set("smtp_port")} aria-label="SMTP port" className="w-20" />
                <select aria-label="SMTP security" value={f.security} onChange={set("security")} className={select}><option value="ssl">SSL</option><option value="starttls">STARTTLS</option></select></span>
              <span className="flex gap-2"><Input value={f.imap_host} onChange={set("imap_host")} aria-label="IMAP server" placeholder="imap.example.com (for replies)" className="min-w-0 flex-1" />
                <Input type="number" value={f.imap_port} onChange={set("imap_port")} aria-label="IMAP port" className="w-20" /></span>
            </>
          )}
          <div className="flex items-center gap-2 sm:col-span-2">
            <Button type="submit" variant="primary" disabled={create.isPending || !f.address}>{create.isPending ? "Signing in…" : way === "local" ? "Add test outbox" : "Connect"}</Button>
            <Button type="button" variant="ghost" onClick={onDone}>Cancel</Button>
            <span className="text-xs text-ink-muted">{way === "local" ? "Nothing is sent anywhere." : "Signing in sends nothing. The mailbox starts paused."}</span>
          </div>
        </form>
      )}
      <ErrorNote error={create.error || oauth.error} />
    </div>
  );
}

export function MailboxPanel() {
  const q = useQuery({ queryKey: ["mailboxes"], queryFn: () => api<Mailbox[]>("/api/mailboxes"), refetchInterval: 15_000 });
  const opts = useQuery({ queryKey: ["mailbox-options"], queryFn: () => api<MailboxOptions>("/api/mailboxes/options") });
  const [adding, setAdding] = useState(false);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    const p = new URLSearchParams(window.location.search);
    if (p.get("mailbox")) setNotice({ ok: true, text: `Connected ${p.get("mailbox")}. It starts paused: check its limits, then start sending.` });
    if (p.get("mailbox_error")) setNotice({ ok: false, text: `Couldn’t connect: ${p.get("mailbox_error")}` });
  }, []);
  const boxes = q.data ?? [];
  const real = boxes.some((b) => b.provider !== "local");
  return (
    <Panel title="Email sending" className="lg:col-span-2" action={!adding && boxes.length > 0 && <Button variant="ghost" className="px-2 py-0.5" onClick={() => setAdding(true)}>Add a mailbox</Button>}>
      <div id="mail" />
      {notice && <p role="status" className={clsx("mx-4 mt-3 rounded-md px-3 py-2 text-sm", notice.ok ? "bg-target-wash text-target" : "bg-disqualify-wash text-disqualify")}>{notice.text}</p>}
      {q.isLoading ? <p className="px-4 py-3 text-sm text-ink-muted">Loading…</p> : boxes.length === 0 && !adding ? (
        <div className="space-y-2 px-4 py-3 text-sm">
          <p className="text-ink-soft">No mailbox yet, so approved sequences wait. Start with the test outbox to see everything work without emailing anyone.</p>
          <Button variant="primary" onClick={() => setAdding(true)}>Add a mailbox</Button>
        </div>
      ) : (
        <ul className="divide-y divide-rule">{boxes.map((mb) => <MailboxRow key={mb.id} mb={mb} opts={opts.data} />)}</ul>
      )}
      {adding && opts.data && <Connect opts={opts.data} onDone={() => setAdding(false)} />}
      {real && opts.data && !opts.data.public_url_ok && (
        <p className="border-t border-rule px-4 py-2 text-xs text-fresh">Real mailboxes can’t send yet: unsubscribe links point at {opts.data.public_url}, which recipients can’t open. Set PUBLIC_URL to your app’s public https address.</p>
      )}
      <ErrorNote error={q.error || opts.error} />
    </Panel>
  );
}

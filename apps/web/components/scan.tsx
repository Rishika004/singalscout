"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, DEMO_DOMAINS, parseDomains, type ScanItem } from "@/lib/api";
import { Button, ErrorNote } from "./ui";

export function useScan() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { domains: string[]; force?: boolean }) =>
      api<ScanItem[]>("/api/accounts/scan", { method: "POST", json: v }),
    onSuccess: () => qc.invalidateQueries(),
  });
}

export function scanReport(items: ScanItem[]): string {
  const by = (s: string) => items.filter((i) => i.status === s).length;
  const parts = [
    by("queued") && `${by("queued")} queued`,
    by("already_queued") && `${by("already_queued")} already in progress`,
    by("skipped") && `${by("skipped")} scanned recently`,
    by("invalid") && `${by("invalid")} not valid domains`,
  ].filter(Boolean);
  return parts.length ? parts.join(", ") : `${items.length} submitted`;
}

export function DemoScan({ label = "Scan 20 demo companies" }: { label?: string }) {
  const scan = useScan();
  return (
    <div className="space-y-2">
      <Button variant="primary" disabled={scan.isPending}
        onClick={() => scan.mutate({ domains: DEMO_DOMAINS })}>
        {scan.isPending ? "Queuing…" : label}
      </Button>
      {scan.data && <p className="text-sm text-ink-muted">{scanReport(scan.data)}. Results appear as each scan finishes.</p>}
      <ErrorNote error={scan.error} />
    </div>
  );
}

export function ScanBox({ onDone }: { onDone?: () => void }) {
  const [text, setText] = useState("");
  const scan = useScan();
  const domains = parseDomains(text);
  return (
    <form className="space-y-2" onSubmit={(e) => {
      e.preventDefault();
      if (domains.length) scan.mutate({ domains }, { onSuccess: () => { setText(""); onDone?.(); } });
    }}>
      <label htmlFor="scan-domains" className="text-sm font-medium">Domains to scan</label>
      <textarea id="scan-domains" value={text} onChange={(e) => setText(e.target.value)} rows={4}
        placeholder={"acme.com\nhttps://www.example.io\none per line, or separated by commas"}
        className="block w-full rounded-md border border-rule bg-paper px-2.5 py-2 font-mono text-xs placeholder:font-sans placeholder:text-ink-muted focus:border-ink-muted focus:outline-none" />
      <div className="flex items-center gap-3">
        <Button type="submit" variant="primary" disabled={!domains.length || scan.isPending}>
          {scan.isPending ? "Queuing…" : domains.length > 1 ? `Scan ${domains.length} domains` : "Scan domain"}
        </Button>
        {scan.data && <span className="text-sm text-ink-muted">{scanReport(scan.data)}</span>}
      </div>
      <ErrorNote error={scan.error} />
    </form>
  );
}

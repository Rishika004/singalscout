"use client";

import { useState } from "react";
import type { Claim, Fact } from "@/lib/api";
import { SourceLink } from "./ui";

type Seg = { text: string; claim?: Claim };

/** Splits text into plain runs and runs that are claims (first match of each claim). */
export function segments(text: string, claims: Claim[]): Seg[] {
  const low = text.toLowerCase();
  const hits: { a: number; b: number; claim: Claim }[] = [];
  for (const c of claims) {
    if (!c.text) continue;
    const a = low.indexOf(c.text.toLowerCase());
    if (a < 0) continue;
    const b = a + c.text.length;
    if (hits.some((h) => a < h.b && b > h.a)) continue; // overlaps an earlier claim
    hits.push({ a, b, claim: c });
  }
  hits.sort((x, y) => x.a - y.a);
  const out: Seg[] = [];
  let i = 0;
  for (const h of hits) {
    if (h.a > i) out.push({ text: text.slice(i, h.a) });
    out.push({ text: text.slice(h.a, h.b), claim: h.claim });
    i = h.b;
  }
  if (i < text.length) out.push({ text: text.slice(i) });
  return out;
}

const KIND: Record<string, string> = {
  signal: "Found by the scan", site: "Their website", hiring: "Their careers page",
  person: "Contact record", seller: "Your offer (Settings)",
};

export function SourceCard({ fact }: { fact: Fact }) {
  return (
    <div className="rounded-md border border-rule bg-mist/60 px-3 py-2 text-sm">
      <p className="text-xs text-ink-muted">{KIND[fact.kind] ?? fact.kind}</p>
      <p className="mt-0.5">{fact.text}</p>
      {fact.snippet !== fact.text && (
        <p className="mt-1 break-words font-mono text-xs text-ink-soft">“{fact.snippet}”</p>
      )}
      <p className="mt-1"><SourceLink source={fact.source_url} /></p>
    </div>
  );
}

/** Message text with every sourced claim highlighted; hover, focus or tap shows its source. */
export function ClaimText({ text, claims, facts }: { text: string; claims: Claim[]; facts: Map<string, Fact> }) {
  const [active, setActive] = useState<string | null>(null);
  const [pinned, setPinned] = useState<string | null>(null);
  const shown = pinned ?? active;
  const fact = shown ? facts.get(shown) : undefined;
  return (
    <div>
      <p className="whitespace-pre-wrap text-[0.9375rem] leading-relaxed">
        {segments(text, claims).map((s, i) => s.claim ? (
          <button key={i} type="button"
            onMouseEnter={() => setActive(s.claim!.fact_id)} onMouseLeave={() => setActive(null)}
            onFocus={() => setActive(s.claim!.fact_id)} onBlur={() => setActive(null)}
            onClick={() => setPinned((p) => p === s.claim!.fact_id ? null : s.claim!.fact_id)}
            aria-expanded={pinned === s.claim.fact_id}
            aria-label={`${s.text}. Show source`}
            className="inline rounded-sm bg-marker/70 px-0.5 text-left text-ink decoration-ink-muted underline-offset-2 hover:bg-marker hover:underline focus:outline-none focus-visible:ring-2 focus-visible:ring-ink-muted">
            {s.text}
          </button>
        ) : <span key={i}>{s.text}</span>)}
      </p>
      {fact && <div className="mt-2"><SourceCard fact={fact} /></div>}
    </div>
  );
}

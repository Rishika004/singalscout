"use client";

import clsx from "clsx";
import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode } from "react";
import type { Kind } from "@/lib/api";

export function Button({ variant = "secondary", className, ...p }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "ghost" | "danger" }) {
  return (
    <button {...p} className={clsx(
      "inline-flex items-center justify-center gap-1.5 rounded-md px-3 py-1.5 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50",
      variant === "primary" && "bg-ink text-paper hover:bg-ink-soft",
      variant === "secondary" && "border border-rule bg-paper text-ink hover:border-ink-muted",
      variant === "ghost" && "text-ink-soft hover:bg-mist",
      variant === "danger" && "text-disqualify hover:bg-disqualify-wash",
      className)} />
  );
}

export function Input({ className, ...p }: InputHTMLAttributes<HTMLInputElement>) {
  return <input {...p} className={clsx(
    "rounded-md border border-rule bg-paper px-2.5 py-1.5 text-sm placeholder:text-ink-muted focus:border-ink-muted focus:outline-none",
    className)} />;
}

export function Panel({ title, action, children, className }:
  { title?: ReactNode; action?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={clsx("rounded-lg border border-rule bg-paper", className)}>
      {title && (
        <header className="flex items-center justify-between gap-3 border-b border-rule px-4 py-2.5">
          <h2 className="text-sm font-semibold">{title}</h2>
          {action}
        </header>
      )}
      {children}
    </section>
  );
}

const KIND_STYLE: Record<string, string> = {
  target: "bg-target-wash text-target",
  integrates_with: "bg-integrates-wash text-integrates",
  integration: "bg-integrates-wash text-integrates",
  disqualify: "bg-disqualify-wash text-disqualify",
};
export const KIND_LABEL: Record<Kind, string> = {
  target: "Target", integrates_with: "Integrates with us", disqualify: "Disqualifies",
};

export function TechTag({ name, kind, fresh }: { name: string; kind?: string | null; fresh?: boolean }) {
  return (
    <span className={clsx("inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs font-medium",
      kind ? KIND_STYLE[kind] : "bg-mist text-ink-soft")}>
      {name}
      {fresh && <span className="font-semibold text-fresh" title="Appeared since the previous scan">new</span>}
    </span>
  );
}

export function Score({ value, size = "sm" }: { value: number | null; size?: "sm" | "lg" }) {
  if (value === null) return <span className="text-ink-muted">–</span>;
  return (
    <span className={clsx("font-semibold tabular-nums",
      value < 0 ? "text-disqualify" : value >= 30 ? "text-target" : "text-ink",
      size === "lg" && "text-3xl tracking-tight")}>
      {Number.isInteger(value) ? value : value.toFixed(1)}
    </span>
  );
}

/** Evidence text with the exact matched part highlighted like a marker pen. */
export function EvidenceText({ text, match, className }:
  { text: string; match: [number, number] | null; className?: string }) {
  const [a, b] = match ?? [0, 0];
  return (
    <code className={clsx("block whitespace-pre-wrap break-all font-mono text-xs leading-5 text-ink-soft", className)}>
      {match ? (<>{text.slice(0, a)}<mark className="rounded-sm bg-marker px-0.5 text-ink">{text.slice(a, b)}</mark>{text.slice(b)}</>) : text}
    </code>
  );
}

export function SourceLink({ source }: { source: string }) {
  if (source.startsWith("http")) {
    const u = new URL(source);
    return <a href={source} target="_blank" rel="noreferrer" className="text-xs text-integrates underline-offset-2 hover:underline">{u.host}{u.pathname === "/" ? "" : u.pathname}</a>;
  }
  if (source.startsWith("record:")) {
    const [, from, provider] = source.split(":");
    const label = { csv: "your CSV import", crm: "your CRM record", signalscout: "the contact record" }[from] ?? "the contact record";
    return <span className="text-xs text-ink-muted">From {label}{provider ? ` (${provider})` : ""}</span>;
  }
  return <span className="text-xs text-ink-muted">{source.replace(/^dns:/, "DNS ")}</span>;
}

export function ErrorNote({ error }: { error: unknown }) {
  if (!error) return null;
  return <p role="alert" className="rounded-md bg-disqualify-wash px-3 py-2 text-sm text-disqualify">
    {error instanceof Error ? error.message : String(error)}
  </p>;
}

export function PageHead({ title, children, sub }: { title: ReactNode; sub?: ReactNode; children?: ReactNode }) {
  return (
    <div className="mb-7 flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        {sub && <p className="mt-1 max-w-prose text-sm text-ink-muted">{sub}</p>}
      </div>
      {children && <div className="flex flex-wrap items-center gap-2">{children}</div>}
    </div>
  );
}

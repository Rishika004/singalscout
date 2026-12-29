"use client";

import clsx from "clsx";
import type { Contact, EmailStatus } from "@/lib/api";
import { fullName } from "@/lib/api";

const STATUS: Record<string, { label: string; cls: string; help: string }> = {
  valid: { label: "Verified", cls: "text-target", help: "The mailbox exists." },
  catch_all: { label: "Catch-all", cls: "text-fresh", help: "The domain accepts any address, so this one can't be confirmed." },
  unknown: { label: "Unconfirmed", cls: "text-ink-muted", help: "The domain receives mail, but the mailbox wasn't checked. Connect ZeroBounce or NeverBounce to confirm." },
  unverified: { label: "Not checked", cls: "text-ink-muted", help: "Verification failed this time; it is retried on the next run." },
  invalid: { label: "Invalid", cls: "text-disqualify", help: "Will never be emailed." },
};

export function EmailState({ status }: { status: EmailStatus }) {
  if (!status) return <span className="text-xs text-ink-muted">Not checked</span>;
  const s = STATUS[status] ?? STATUS.unknown;
  return <span className={clsx("text-xs font-medium", s.cls)} title={s.help}>{s.label}</span>;
}

export const SOURCE_LABEL: Record<string, string> = {
  signalscout: "Found by SignalScout", crm: "Already in your CRM", csv: "Imported from CSV",
};

export function ContactLine({ c, showCompany }: { c: Contact; showCompany?: boolean }) {
  return (
    <div className="min-w-0">
      <p className="font-medium">
        {fullName(c)}
        {c.linkedin_url && (
          <a href={c.linkedin_url} target="_blank" rel="noreferrer" className="ml-2 text-xs font-normal text-integrates hover:underline">LinkedIn</a>
        )}
      </p>
      <p className="truncate text-sm text-ink-soft">{c.title ?? "No title"}{showCompany && <span className="text-ink-muted">, {c.company_name || c.company_domain}</span>}</p>
      {c.email && (
        <p className="mt-0.5 flex flex-wrap items-baseline gap-2 text-xs">
          <span className={clsx("font-mono", c.email_status === "invalid" && "text-ink-muted line-through")}>{c.email}</span>
          <EmailState status={c.email_status} />
        </p>
      )}
    </div>
  );
}

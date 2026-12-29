"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import { api, type Job, type RepliesPage } from "@/lib/api";

const NAV = [
  { href: "/", label: "Dashboard" },
  { href: "/accounts", label: "Accounts" },
  { href: "/contacts", label: "Contacts" },
  { href: "/approvals", label: "Approvals" },
  { href: "/outbox", label: "Outbox" },
  { href: "/replies", label: "Replies" },
  { href: "/library", label: "Signal library" },
  { href: "/integrations", label: "Integrations" },
  { href: "/settings", label: "Settings" },
];

function Mark() {
  // three bars rising: a signal getting stronger
  return (
    <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden className="shrink-0">
      <rect x="2" y="12" width="4" height="8" rx="1" fill="#64737A" />
      <rect x="9" y="7" width="4" height="13" rx="1" fill="#3B474D" />
      <rect x="16" y="2" width="4" height="18" rx="1" fill="#0F766E" />
    </svg>
  );
}

export function useActiveJobs() {
  return useQuery({
    queryKey: ["jobs", "active"],
    queryFn: async () => {
      const [queued, running] = await Promise.all([
        api<Job[]>("/api/jobs?status=queued&limit=500"),
        api<Job[]>("/api/jobs?status=running&limit=500"),
      ]);
      return [...running, ...queued];
    },
    refetchInterval: (q) => ((q.state.data?.length ?? 0) > 0 ? 2_000 : 10_000),
  });
}

function WorkStatus() {
  const { data, isError } = useActiveJobs();
  if (isError) return <p className="text-xs text-disqualify">API not reachable</p>;
  const n = data?.length ?? 0;
  if (!n) return <p className="text-xs text-ink-muted">Workers idle</p>;
  const stages = Array.from(new Set(data!.map((j) => j.stage)));
  return (
    <p className="text-xs text-target" aria-live="polite">
      <span className="mr-1.5 inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-target align-middle" />
      {n} {n === 1 ? "job" : "jobs"} running: {stages.join(", ")}
    </p>
  );
}

function useOpenReplies(enabled: boolean) {
  return useQuery({
    queryKey: ["replies", "badge"],
    queryFn: () => api<RepliesPage>("/api/replies?view=open"),
    select: (d) => d.counts.open ?? 0,
    refetchInterval: 30_000,
    enabled,
  });
}

export function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const bare = path.startsWith("/u/"); // the unsubscribe page people open from an email
  const replies = useOpenReplies(!bare);
  const active = (href: string) => (href === "/" ? path === "/" : path.startsWith(href));
  if (bare) return <>{children}</>;
  return (
    <div className="md:grid md:min-h-screen md:grid-cols-[13rem_1fr]">
      <aside className="flex items-center gap-6 border-b border-rule bg-paper px-4 py-3 md:sticky md:top-0 md:h-screen md:flex-col md:items-stretch md:border-b-0 md:border-r md:px-4 md:py-6">
        <Link href="/" className="flex items-center gap-2 font-semibold tracking-tight">
          <Mark /> SignalScout
        </Link>
        <nav className="flex gap-1 overflow-x-auto md:mt-6 md:flex-col" aria-label="Main">
          {NAV.map((n) => (
            <Link key={n.href} href={n.href} aria-current={active(n.href) ? "page" : undefined}
              className={clsx("whitespace-nowrap rounded-md px-3 py-1.5 text-sm",
                active(n.href) ? "bg-mist font-semibold text-ink" : "text-ink-soft hover:bg-mist/60")}>
              {n.label}
              {n.href === "/replies" && !!replies.data && (
                <span className="ml-1.5 rounded bg-marker px-1 text-xs font-semibold tabular-nums text-ink" aria-label={`${replies.data} to handle`}>{replies.data}</span>
              )}
            </Link>
          ))}
        </nav>
        <div className="ml-auto hidden md:ml-0 md:mt-auto md:block md:space-y-2">
          <WorkStatus />
          <Link href="/status" className="block text-xs text-ink-muted underline-offset-2 hover:underline">
            System status
          </Link>
        </div>
      </aside>
      <main className="min-w-0 px-4 py-6 md:px-10 md:py-9">
        <div className="mx-auto max-w-6xl">{children}</div>
      </main>
    </div>
  );
}

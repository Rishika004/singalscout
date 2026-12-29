"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, type Summary } from "@/lib/api";
import { DemoScan } from "@/components/scan";
import { ErrorNote, PageHead, Panel, Score, TechTag } from "@/components/ui";
import { useActiveJobs } from "@/components/shell";

function Funnel({ steps }: { steps: Summary["funnel"] }) {
  const top = Math.max(steps[0]?.count ?? 0, 1);
  return (
    <ol className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-rule bg-rule sm:grid-cols-4">
      {steps.map((s, i) => (
        <li key={s.stage} className="relative bg-paper px-4 pb-4 pt-3">
          <p className="text-sm text-ink-muted">{s.stage}</p>
          <p className="mt-1 text-3xl font-semibold tracking-tight tabular-nums">{s.count}</p>
          <p className="text-xs text-ink-muted">
            {i === 0 ? "accounts" : `${Math.round((s.count / top) * 100)}% of scanned`}
          </p>
          <span aria-hidden className="absolute bottom-0 left-0 h-1 bg-target"
            style={{ width: `${(s.count / top) * 100}%`, opacity: 0.35 + 0.65 * ((i + 1) / steps.length) }} />
        </li>
      ))}
    </ol>
  );
}

export default function Dashboard() {
  const jobs = useActiveJobs();
  const busy = (jobs.data?.length ?? 0) > 0;
  const { data, error, isLoading } = useQuery({
    queryKey: ["summary"],
    queryFn: () => api<Summary>("/api/analytics/summary?days=30"),
    refetchInterval: busy ? 3_000 : false,
  });

  if (isLoading) return <p className="text-sm text-ink-muted">Loading…</p>;
  if (error || !data) return <ErrorNote error={error ?? "No data"} />;
  const k = data.kpis;

  if (k.accounts === 0) {
    return (
      <div className="max-w-xl pt-10">
        <h1 className="text-2xl font-semibold tracking-tight">No accounts yet</h1>
        <p className="mt-2 text-ink-soft">
          Scan a few company websites and SignalScout will list the tools each one runs, with
          the exact line of code or DNS record that proves it, then score them against your ICP.
        </p>
        <div className="mt-6"><DemoScan /></div>
        <p className="mt-6 text-sm text-ink-muted">
          Or <Link href="/accounts" className="text-integrates underline-offset-2 hover:underline">add your own domains</Link>.
        </p>
      </div>
    );
  }

  const chart = data.signals_by_day.map((d) => ({
    ...d, label: new Date(d.day).toLocaleDateString(undefined, { day: "numeric", month: "short" }),
    found: d.signals - d.new,
  }));
  const maxTech = Math.max(...data.top_technologies.map((t) => t.accounts), 1);

  return (
    <>
      <PageHead title="Dashboard"
        sub={`${k.scanned} of ${k.accounts} accounts scanned. Signals sync to ${data.crm_provider === "hubspot" ? "HubSpot" : "the built-in CRM"}.`}>
        {k.jobs_failed > 0 && (
          <Link href="/status#failed" className="text-sm text-disqualify underline-offset-2 hover:underline">
            {k.jobs_failed} failed {k.jobs_failed === 1 ? "job" : "jobs"}
          </Link>
        )}
      </PageHead>

      <Funnel steps={data.funnel} />

      <div className="mt-6 grid gap-6 lg:grid-cols-[1fr_20rem]">
        <Panel title="Hot accounts" action={<Link href="/accounts" className="text-sm text-integrates hover:underline">All accounts</Link>}>
          <ul className="divide-y divide-rule">
            {data.hot_accounts.map((a) => (
              <li key={a.id}>
                <Link href={`/accounts/${a.id}`} className="grid grid-cols-[3.5rem_1fr] items-baseline gap-3 px-4 py-3 hover:bg-mist/50">
                  <span className="text-right text-xl"><Score value={a.score} /></span>
                  <span className="min-w-0">
                    <span className="font-medium">{a.name || a.domain}</span>
                    {a.name && <span className="ml-2 text-sm text-ink-muted">{a.domain}</span>}
                    <span className="mt-1 flex flex-wrap gap-1">
                      {a.technologies.length ? a.technologies.map((t) => (
                        <TechTag key={t} name={t} fresh={a.new_signals.includes(t)} />
                      )) : <span className="text-xs text-ink-muted">No signals found</span>}
                    </span>
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </Panel>

        <Panel title="Most common signals">
          <ul className="space-y-2.5 px-4 py-3">
            {data.top_technologies.map((t) => (
              <li key={t.technology}>
                <Link href={`/accounts?tech=${encodeURIComponent(t.technology)}`} className="group block">
                  <span className="flex justify-between text-sm">
                    <span className="group-hover:underline">{t.technology}</span>
                    <span className="tabular-nums text-ink-muted">{t.accounts}</span>
                  </span>
                  <span className="mt-1 block h-1.5 rounded-full bg-mist">
                    <span className={`block h-full rounded-full ${t.kind === "disqualify" ? "bg-disqualify" : t.kind === "integrates_with" ? "bg-integrates" : t.kind ? "bg-target" : "bg-ink-muted"}`}
                      style={{ width: `${(t.accounts / maxTech) * 100}%` }} />
                  </span>
                </Link>
              </li>
            ))}
            {!data.top_technologies.length && <li className="text-sm text-ink-muted">Nothing detected yet.</li>}
          </ul>
        </Panel>
      </div>

      <Panel className="mt-6" title="Signals found per day, last 30 days">
        <div className="h-56 px-2 py-4">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={chart} margin={{ left: 0, right: 8 }}>
              <CartesianGrid vertical={false} stroke="#D3DBD9" />
              <XAxis dataKey="label" tick={{ fontSize: 11, fill: "#64737A" }} tickLine={false} axisLine={false} interval={4} />
              <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: "#64737A" }} tickLine={false} axisLine={false} width={32} />
              <Tooltip cursor={{ fill: "#EDF0EF" }} contentStyle={{ fontSize: 12, borderRadius: 6, borderColor: "#D3DBD9" }} />
              <Bar dataKey="found" name="First detection" stackId="s" fill="#0F766E" />
              <Bar dataKey="new" name="Rolled out since last scan" stackId="s" fill="#9A6700" radius={[2, 2, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </Panel>
    </>
  );
}

// System status: service health from /readyz plus recent failed jobs.
import { ago, type Job } from "@/lib/api";

export const dynamic = "force-dynamic";
export const metadata = { title: "System status" };

type Check = { name: string; ok: boolean; latency_ms: number; detail: string };
type Readiness = { status: string; version: string; checks: Check[] };

const base = () => process.env.API_INTERNAL_URL ?? "http://localhost:8000";

async function get<T>(path: string): Promise<{ data: T | null; error: string | null }> {
  try {
    const res = await fetch(`${base()}${path}`, { cache: "no-store" });
    return { data: (await res.json()) as T, error: null };
  } catch (e) {
    return { data: null, error: e instanceof Error ? e.message : String(e) };
  }
}

export default async function Status() {
  const [ready, failed] = await Promise.all([
    get<Readiness>("/readyz"), get<Job[]>("/api/jobs?status=failed&limit=50"),
  ]);
  const ok = ready.data?.status === "ok";
  return (
    <div className="max-w-3xl space-y-6">
      <h1 className="text-2xl font-semibold tracking-tight">System status</h1>
      <section className="rounded-lg border border-rule bg-paper">
        <header className="flex items-center justify-between border-b border-rule px-4 py-2.5">
          <h2 className="text-sm font-semibold">Services</h2>
          <span className={`rounded px-2 py-0.5 text-xs font-medium ${ok ? "bg-target-wash text-target" : "bg-disqualify-wash text-disqualify"}`}>
            {ready.data ? (ok ? "All services up" : "Degraded") : "API unreachable"}
          </span>
        </header>
        {ready.error && <p className="px-4 py-3 text-sm text-disqualify">Could not reach the API: {ready.error}</p>}
        <ul className="divide-y divide-rule">
          {ready.data?.checks.map((c) => (
            <li key={c.name} className="flex items-start justify-between gap-4 px-4 py-2 text-sm">
              <span className="flex items-center gap-2">
                <span className={`h-2 w-2 rounded-full ${c.ok ? "bg-target" : "bg-disqualify"}`} />
                <span className="font-medium">{c.name.replace("_", " ")}</span>
              </span>
              <span className="text-right text-ink-muted">{c.detail}, {c.latency_ms} ms</span>
            </li>
          ))}
        </ul>
        {ready.data && <p className="border-t border-rule px-4 py-2 text-xs text-ink-muted">API version {ready.data.version}</p>}
      </section>

      <section id="failed" className="rounded-lg border border-rule bg-paper">
        <header className="border-b border-rule px-4 py-2.5"><h2 className="text-sm font-semibold">Failed jobs</h2></header>
        <ul className="divide-y divide-rule text-sm">
          {(failed.data ?? []).map((j) => (
            <li key={j.id} className="px-4 py-2">
              <span className="font-medium">{String((j.payload_json as { domain?: string }).domain ?? j.stage)}</span>
              <span className="ml-2 text-xs text-ink-muted">{j.stage}, {j.attempts} {j.attempts === 1 ? "attempt" : "attempts"}, {ago(j.updated_at ?? j.created_at)}</span>
              <p className="text-xs text-disqualify">{j.error}</p>
            </li>
          ))}
          {!failed.data?.length && <li className="px-4 py-3 text-ink-muted">No failed jobs.</li>}
        </ul>
      </section>
    </div>
  );
}

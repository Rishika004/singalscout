// M1 placeholder: system status. The real Dashboard arrives in M4.
export const dynamic = "force-dynamic";

type Check = { name: string; ok: boolean; latency_ms: number; detail: string };
type Readiness = { status: string; version: string; checks: Check[] };

async function getReadiness(): Promise<{ data: Readiness | null; error: string | null }> {
  const base = process.env.API_INTERNAL_URL ?? "http://localhost:8000";
  try {
    const res = await fetch(`${base}/readyz`, { cache: "no-store" });
    return { data: (await res.json()) as Readiness, error: null };
  } catch (e) {
    return { data: null, error: e instanceof Error ? e.message : String(e) };
  }
}

export default async function Home() {
  const { data, error } = await getReadiness();
  const ok = data?.status === "ok";

  return (
    <main className="mx-auto max-w-2xl px-6 py-16">
      <h1 className="text-3xl font-semibold tracking-tight">SignalScout</h1>
      <p className="mt-2 text-zinc-600">
        Technographic signals in, evidenced accounts and grounded outreach out.
      </p>

      <section className="mt-10 rounded-lg border border-zinc-200 bg-white p-6">
        <div className="flex items-center justify-between">
          <h2 className="font-medium">System status</h2>
          <span
            className={`rounded-full px-2.5 py-0.5 text-sm font-medium ${
              ok ? "bg-emerald-100 text-emerald-800" : "bg-amber-100 text-amber-800"
            }`}
          >
            {data ? data.status : "api unreachable"}
          </span>
        </div>

        {error && <p className="mt-4 text-sm text-red-700">Could not reach the API: {error}</p>}

        {data && (
          <ul className="mt-4 divide-y divide-zinc-100">
            {data.checks.map((c) => (
              <li key={c.name} className="flex items-start justify-between gap-4 py-2 text-sm">
                <span className="flex items-center gap-2">
                  <span className={`h-2 w-2 rounded-full ${c.ok ? "bg-emerald-500" : "bg-red-500"}`} />
                  <span className="font-medium">{c.name}</span>
                </span>
                <span className="text-right text-zinc-500">
                  {c.detail} · {c.latency_ms} ms
                </span>
              </li>
            ))}
          </ul>
        )}
        {data && <p className="mt-4 text-xs text-zinc-400">API v{data.version}</p>}
      </section>
    </main>
  );
}

// Same-origin proxy to the FastAPI service, so the browser never needs CORS or the
// API's address. API_INTERNAL_URL is read at request time (works in the standalone build).
export const dynamic = "force-dynamic";

const HOP = new Set(["host", "connection", "content-length", "transfer-encoding"]);

async function proxy(req: Request, { params }: { params: { path: string[] } }) {
  const base = process.env.API_INTERNAL_URL ?? "http://localhost:8000";
  const url = new URL(req.url);
  const target = `${base}/${params.path.map(encodeURIComponent).join("/")}${url.search}`;
  const headers = new Headers();
  req.headers.forEach((v, k) => { if (!HOP.has(k.toLowerCase())) headers.set(k, v); });
  const body = req.method === "GET" || req.method === "HEAD" ? undefined : await req.arrayBuffer();
  try {
    // redirect: "manual" hands redirects (OAuth sign-in) to the browser
    const res = await fetch(target, { method: req.method, headers, body, cache: "no-store", redirect: "manual" });
    const out = new Headers(res.headers);
    out.delete("content-encoding");
    out.delete("content-length");
    return new Response(res.body, { status: res.status, headers: out });
  } catch (e) {
    return Response.json(
      { detail: `The SignalScout API is not reachable (${e instanceof Error ? e.message : e}).` },
      { status: 502 },
    );
  }
}

export { proxy as GET, proxy as POST, proxy as PUT, proxy as PATCH, proxy as DELETE };

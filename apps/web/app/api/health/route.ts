export const dynamic = "force-dynamic";

// Container health check for the web service itself.
export function GET() {
  return Response.json({ status: "ok" });
}

"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { Button } from "@/components/ui";

type Info = { email: string; sender: string; unsubscribed: boolean };

export default function UnsubscribePage({ params }: { params: { token: string } }) {
  const path = `/webhooks/unsubscribe/${encodeURIComponent(params.token)}`;
  const q = useQuery({ queryKey: ["unsubscribe", params.token], queryFn: () => api<Info>(path), retry: false });
  const go = useMutation({ mutationFn: () => api<Info>(path, { method: "POST" }) });
  const info = go.data ?? q.data;
  const from = info?.sender ? `from ${info.sender}` : "from us";
  return (
    <main className="mx-auto mt-24 max-w-md px-6 text-center">
      {q.isError ? (
        <p className="text-ink-soft">This unsubscribe link isn’t valid. If you keep getting emails, reply to one and ask to be removed.</p>
      ) : !info ? <p className="text-ink-muted">Loading…</p> : info.unsubscribed ? (
        <>
          <h1 className="text-xl font-semibold">You’re unsubscribed</h1>
          <p className="mt-2 text-ink-soft">{info.email} won’t get any more emails {from}.</p>
        </>
      ) : (
        <>
          <h1 className="text-xl font-semibold">Unsubscribe {info.email}?</h1>
          <p className="mt-2 text-ink-soft">You won’t get any more emails {from}.</p>
          <Button variant="primary" className="mt-5" disabled={go.isPending} onClick={() => go.mutate()}>Unsubscribe</Button>
          {go.isError && <p className="mt-3 text-sm text-disqualify">That didn’t work. Reply to the email and ask to be removed.</p>}
        </>
      )}
    </main>
  );
}

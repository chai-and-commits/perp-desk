"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useEventStream } from "@/lib/sse";
import ApprovalTicket, { type Ticket, type TicketResult } from "@/components/approval/ApprovalTicket";
import { ErrorBox, Spinner, StreamBadge } from "@/components/run/primitives";

const REFRESH_ON = new Set(["run.intent", "gate.result", "order.update", "kill_switch", "run.completed"]);

export default function ApprovalsPage() {
  const [tickets, setTickets] = useState<Ticket[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  // Tickets resolved in this session stay on screen so the outcome (order id / gate re-check / reason) is visible.
  const [resolved, setResolved] = useState<Record<string, { t: Ticket; r: TicketResult }>>({});
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const load = useCallback(async () => {
    try {
      setTickets(await api<Ticket[]>("/approvals"));
      setErr(null);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const stream = useEventStream("/api/stream", (e) => {
    if (!REFRESH_ON.has(e.type) && !e.type.startsWith("approval")) return;
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(load, 300);
  });

  const onResolved = (id: string, r: TicketResult) => {
    const t = tickets?.find((x) => x.intent.id === id);
    if (t) setResolved((prev) => ({ ...prev, [id]: { t, r } }));
    load();
  };

  const pending = (tickets ?? []).filter((t) => !resolved[t.intent.id]);
  const done = Object.values(resolved);

  return (
    <main className="min-h-screen bg-black mx-auto max-w-7xl space-y-3 p-4 text-zinc-200">
      <div className="flex items-center gap-3">
        <h1 className="text-lg font-semibold">Approvals</h1>
        <span className="text-xs text-zinc-500 tabular-nums">{tickets ? `${pending.length} pending` : ""}</span>
        <button onClick={load} className="text-xs text-sky-400 hover:underline">Refresh</button>
        <span className="ml-auto">
          <StreamBadge state={stream} />
        </span>
      </div>
      <p className="text-xs text-zinc-500">
        Orders proposed by the agents that passed the risk gate and need a human. You can resize before approving; the gate re-checks the new size before anything is sent.
      </p>
      {stream === "disconnected" && <p role="alert" className="text-xs text-amber-300">Live updates disconnected — new tickets may not appear until you refresh.</p>}
      {err && <ErrorBox error={err} onRetry={load} />}
      {!err && tickets === null && <Spinner label="Loading approvals" />}
      {tickets && pending.length === 0 && <p className="rounded border border-zinc-800 p-6 text-center text-sm text-zinc-500">No orders waiting for approval.</p>}
      {pending.map((t) => (
        <ApprovalTicket key={t.intent.id} t={t} onResolved={onResolved} />
      ))}
      {done.length > 0 && (
        <section className="space-y-3 pt-4">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-zinc-400">Resolved this session</h2>
          {done.map(({ t, r }) => (
            <ApprovalTicket key={t.intent.id} t={t} result={r} onResolved={onResolved} />
          ))}
        </section>
      )}
    </main>
  );
}

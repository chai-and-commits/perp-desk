"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useEventStream } from "@/lib/sse";
import type { Run } from "@/lib/types";
import NewRunForm from "@/components/run/NewRunForm";
import RunsTable from "@/components/run/RunsTable";
import { ErrorBox, Panel, Spinner, StreamBadge } from "@/components/run/primitives";

export default function RunsPage() {
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const load = useCallback(async () => {
    try {
      setRuns(await api<Run[]>("/runs?limit=50"));
      setErr(null);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Refresh (debounced) whenever any run changes state on the global stream.
  const stream = useEventStream("/api/stream", (e) => {
    if (!e.type.startsWith("run.")) return;
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(load, 400);
  });

  return (
    <main className="min-h-screen bg-black mx-auto max-w-7xl space-y-3 p-4 text-zinc-200">
      <div className="flex items-center justify-between">
        <h1 className="text-lg font-semibold">Analysis runs</h1>
        <StreamBadge state={stream} />
      </div>
      <NewRunForm />
      <Panel title="Recent runs" right={<button onClick={load} className="text-[11px] normal-case text-sky-400 hover:underline">Refresh</button>}>
        {err && <ErrorBox error={err} onRetry={load} />}
        {!err && runs === null && <Spinner label="Loading runs" />}
        {runs && <RunsTable runs={runs} />}
      </Panel>
    </main>
  );
}

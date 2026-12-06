"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { post } from "@/lib/api";
import { Panel } from "./primitives";

const SYMBOLS = ["BTC", "ETH", "SOL"] as const;

export default function NewRunForm() {
  const router = useRouter();
  const [symbol, setSymbol] = useState<string>("BTC");
  const [asOf, setAsOf] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      // datetime-local has no zone; the label says UTC, so interpret it as UTC.
      const body: { symbol: string; as_of?: string } = { symbol };
      if (asOf) body.as_of = new Date(`${asOf}:00Z`).toISOString();
      const { run_id } = await post<{ run_id: string }>("/runs", body);
      router.push(`/runs/${run_id}`);
    } catch (x) {
      setErr(x instanceof Error ? x.message : String(x));
      setBusy(false);
    }
  }

  return (
    <Panel title="New analysis">
      <form onSubmit={submit} className="flex flex-wrap items-end gap-3 text-sm">
        <label className="flex flex-col gap-1 text-xs text-zinc-400">
          Symbol
          <select value={symbol} onChange={(e) => setSymbol(e.target.value)} className="rounded border border-zinc-700 bg-zinc-900 px-2 py-1 text-sm text-zinc-100">
            {SYMBOLS.map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-zinc-400">
          As-of (UTC, optional — blank = now)
          <input type="datetime-local" value={asOf} onChange={(e) => setAsOf(e.target.value)} className="rounded border border-zinc-700 bg-zinc-900 px-2 py-1 text-sm text-zinc-100 [color-scheme:dark]" />
        </label>
        <button type="submit" disabled={busy} className="rounded bg-sky-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-50">
          {busy ? "Starting…" : "Run analysis"}
        </button>
        {err && <span role="alert" className="text-xs text-rose-300">Could not start: {err}</span>}
      </form>
      <p className="mt-2 text-[11px] text-zinc-500">Agents only see data stamped at or before the as-of time. The run never places an order directly — every proposal goes through the risk gate.</p>
    </Panel>
  );
}

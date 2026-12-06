"use client";
import Link from "next/link";
import type { Run } from "@/lib/types";
import { num, ts, usd } from "@/lib/format";
import { NetworkBadge, tnum } from "./primitives";

export function duration(start: string | null | undefined, end: string | null | undefined): string {
  if (!start) return "—";
  const ms = (end ? new Date(end).getTime() : Date.now()) - new Date(start).getTime();
  if (!isFinite(ms) || ms < 0) return "—";
  const s = ms / 1000;
  return s < 60 ? `${s.toFixed(1)}s` : `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
}

export function statusLabel(status: string): { icon: string; text: string; cls: string } {
  switch (status) {
    case "running":
      return { icon: "◐", text: "RUNNING", cls: "text-sky-300" };
    case "completed":
      return { icon: "✓", text: "COMPLETED", cls: "text-emerald-300" };
    case "no_trade":
      return { icon: "✓", text: "NO TRADE", cls: "text-zinc-300" };
    case "failed":
      return { icon: "✗", text: "FAILED", cls: "text-rose-300" };
    case "budget_exceeded":
      return { icon: "✗", text: "BUDGET EXCEEDED", cls: "text-amber-300" };
    default:
      return { icon: "·", text: status.toUpperCase(), cls: "text-zinc-400" };
  }
}

export function OutcomeWord({ outcome, status }: { outcome: string | null; status: string }) {
  if (outcome === "intent") return <span className="font-semibold text-sky-300">INTENT</span>;
  if (outcome === "no_trade" || status === "no_trade") return <span className="font-semibold text-zinc-300">NO TRADE</span>;
  return <span className="text-zinc-600">—</span>;
}

export default function RunsTable({ runs }: { runs: Run[] }) {
  if (!runs.length) return <p className="p-4 text-sm text-zinc-500">No runs yet. Start one with “New analysis” above.</p>;
  return (
    <div className="overflow-x-auto">
      <table className={`w-full text-xs ${tnum}`}>
        <thead>
          <tr className="border-b border-zinc-800 text-left text-[11px] uppercase tracking-wider text-zinc-500">
            <th className="px-2 py-1 font-normal">Started (UTC)</th>
            <th className="px-2 py-1 font-normal">Symbol</th>
            <th className="px-2 py-1 font-normal">Net</th>
            <th className="px-2 py-1 font-normal">Status</th>
            <th className="px-2 py-1 font-normal">Outcome</th>
            <th className="px-2 py-1 font-normal">Model profile</th>
            <th className="px-2 py-1 text-right font-normal">Cost</th>
            <th className="px-2 py-1 text-right font-normal">Tokens in/out</th>
            <th className="px-2 py-1 text-right font-normal">Duration</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => {
            const st = statusLabel(r.status);
            return (
              <tr key={r.id} className="border-b border-zinc-900 hover:bg-zinc-900/60">
                <td className="px-2 py-1">
                  <Link href={`/runs/${r.id}`} className="text-sky-400 hover:underline">
                    {ts(r.started_at)}
                  </Link>
                </td>
                <td className="px-2 py-1 font-semibold text-zinc-100">{r.symbol}</td>
                <td className="px-2 py-1">
                  <NetworkBadge network={r.network} />
                </td>
                <td className={`px-2 py-1 ${st.cls}`}>
                  {st.icon} {st.text}
                </td>
                <td className="px-2 py-1">
                  <OutcomeWord outcome={r.outcome} status={r.status} />
                </td>
                <td className="px-2 py-1 text-zinc-300">{r.model_profile}</td>
                <td className="px-2 py-1 text-right">{usd(Number(r.cost_usd), 4)}</td>
                <td className="px-2 py-1 text-right">
                  {num(r.tokens_in, 0)} / {num(r.tokens_out, 0)}
                </td>
                <td className="px-2 py-1 text-right">{duration(r.started_at, r.finished_at)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

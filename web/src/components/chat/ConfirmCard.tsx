"use client";
import { useEffect, useState } from "react";
import { post } from "@/lib/api";
import { normalizeChecks } from "./parse";

export interface ConfirmData {
  token: string;
  action: string;
  summary: string;
  params?: Record<string, unknown>;
  gate_preview?: unknown;
}
export type CardState = {
  status: "pending" | "confirming" | "cancelling" | "confirmed" | "cancelled" | "failed" | "expired";
  message?: string;
};

const TTL_MS = 5 * 60 * 1000;
const fmt = (v: unknown) => (typeof v === "object" && v !== null ? JSON.stringify(v) : String(v));

export default function ConfirmCard({ data, state, onState, issuedAt }: {
  data: ConfirmData; state: CardState; onState: (s: CardState) => void; issuedAt: number;
}) {
  const [now, setNow] = useState(() => Date.now());
  const remaining = Math.max(0, issuedAt + TTL_MS - now);
  const live = state.status === "pending";
  useEffect(() => {
    if (!live) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [live]);
  useEffect(() => {
    if (live && remaining === 0) onState({ status: "expired" });
  }, [live, remaining, onState]);

  const network = (data.params?.network ?? (data.gate_preview as { network?: unknown } | undefined)?.network) as string | undefined;
  const checks = normalizeChecks(data.gate_preview);
  const params = Object.entries(data.params ?? {}).filter(([k]) => k !== "network");
  const mm = String(Math.floor(remaining / 60000));
  const ss = String(Math.floor((remaining % 60000) / 1000)).padStart(2, "0");

  async function act(kind: "confirm" | "cancel") {
    onState({ status: kind === "confirm" ? "confirming" : "cancelling" });
    try {
      const r = await post<{ ok?: boolean; result?: unknown }>(`/chat/${kind}`, { token: data.token });
      if (kind === "cancel") onState({ status: "cancelled", message: "Cancelled. Nothing was executed." });
      else if (r?.ok === false) onState({ status: "failed", message: r.result ? fmt(r.result) : "Rejected" });
      else onState({ status: "confirmed", message: r?.result != null ? fmt(r.result) : "Executed." });
    } catch (e) {
      onState({ status: "failed", message: e instanceof Error ? e.message : "Request failed" });
    }
  }

  const busy = state.status === "confirming" || state.status === "cancelling";
  const tone = state.status === "failed" ? "text-red-600 dark:text-red-400" : state.status === "confirmed" ? "text-green-700 dark:text-green-400" : "opacity-70";
  return (
    <div role="group" aria-label="Confirmation required" className="rounded-lg border-2 border-amber-500/70 bg-amber-500/10 p-3 text-sm">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-semibold uppercase tracking-wide text-amber-700 dark:text-amber-400">Confirm action</span>
        <span className="flex items-center gap-2">
          {network && (
            <span className={`rounded px-1.5 py-0.5 text-xs font-semibold uppercase ${network === "mainnet" ? "bg-red-600 text-white" : "bg-neutral-500/20"}`}>{network}</span>
          )}
          {live && <span className="text-xs tabular-nums opacity-70" aria-label="time left">{mm}:{ss}</span>}
        </span>
      </div>
      <p className="mt-1 font-medium">{data.summary}</p>
      <p className="font-mono text-xs opacity-70">{data.action}</p>
      {params.length > 0 && (
        <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs tabular-nums">
          {params.map(([k, v]) => (
            <div key={k} className="contents"><dt className="opacity-60">{k}</dt><dd className="break-all font-mono">{fmt(v)}</dd></div>
          ))}
        </dl>
      )}
      {checks.length > 0 && (
        <ul className="mt-2 space-y-0.5 text-xs" aria-label="Risk gate preview">
          {checks.map((c, i) => (
            <li key={i} className={c.passed ? "text-green-700 dark:text-green-400" : "text-red-600 dark:text-red-400"}>
              <span aria-hidden>{c.passed ? "✓" : "✗"}</span> <span className="sr-only">{c.passed ? "passed" : "failed"}</span>
              {c.name}{c.detail ? <span className="opacity-70">: {c.detail}</span> : null}
            </li>
          ))}
        </ul>
      )}
      {live || busy ? (
        <>
          <p className="mt-2 text-xs opacity-80">Typing &quot;yes&quot; in chat does not confirm anything. Only the Confirm button executes this action.</p>
          <div className="mt-2 flex gap-2">
            <button type="button" disabled={!live} onClick={() => act("confirm")}
              className="rounded bg-amber-600 px-3 py-1 text-xs font-semibold text-white hover:bg-amber-700 disabled:opacity-50">
              {state.status === "confirming" ? "Confirming…" : "Confirm"}
            </button>
            <button type="button" disabled={!live} onClick={() => act("cancel")}
              className="rounded border border-neutral-500/50 px-3 py-1 text-xs hover:bg-neutral-500/10 disabled:opacity-50">
              {state.status === "cancelling" ? "Cancelling…" : "Cancel"}
            </button>
          </div>
        </>
      ) : (
        <p role="status" className={`mt-2 text-xs ${tone}`}>
          {state.status === "expired" ? "Expired. Ask again to get a new confirmation." : state.status === "failed" ? `Failed: ${state.message}` : state.status === "confirmed" ? `Confirmed: ${state.message}` : state.message}
        </p>
      )}
    </div>
  );
}

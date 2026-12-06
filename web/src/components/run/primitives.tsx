"use client";
// Small local building blocks for the run + approval views. Kept here (not components/ui) on purpose:
// the shared ui kit is built in parallel and this area must not depend on it.
import Link from "next/link";
import type { ReactNode } from "react";
import type { Evidence, GateCheck, Network } from "@/lib/types";
import { num } from "@/lib/format";

export const tnum = "tabular-nums [font-variant-numeric:tabular-nums]";

export function Panel({ title, right, children, className = "" }: { title?: ReactNode; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`rounded border border-zinc-800 bg-zinc-950 ${className}`}>
      {title !== undefined && (
        <header className="flex items-center justify-between gap-2 border-b border-zinc-800 px-3 py-1.5 text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
          <span>{title}</span>
          {right}
        </header>
      )}
      <div className="p-3">{children}</div>
    </section>
  );
}

export function NetworkBadge({ network }: { network: Network | string }) {
  const cls =
    network === "mainnet"
      ? "border-red-500 text-red-400 font-bold"
      : network === "testnet"
        ? "border-amber-500/60 text-amber-300"
        : "border-zinc-600 text-zinc-300";
  return (
    <span className={`inline-block rounded border px-1.5 py-0.5 text-[10px] uppercase tracking-wider ${cls}`} title={`Network: ${network}`}>
      {String(network).toUpperCase()}
    </span>
  );
}

/** Buy/sell always as a word + arrow, never colour alone. */
export function SideWord({ side }: { side: string }) {
  const buy = side === "buy" || side === "long";
  return (
    <span className={`font-semibold ${buy ? "text-emerald-400" : "text-rose-400"}`}>
      {buy ? "▲ BUY / LONG" : "▼ SELL / SHORT"}
    </span>
  );
}

export function Tooltip({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <span className="group relative inline-flex">
      <span tabIndex={0} className="cursor-help underline decoration-dotted underline-offset-2 outline-none focus-visible:ring-1 focus-visible:ring-sky-500">
        {label}
      </span>
      <span role="tooltip" className="pointer-events-none absolute left-0 top-full z-20 mt-1 hidden w-72 rounded border border-zinc-700 bg-zinc-900 p-2 text-xs font-normal normal-case tracking-normal text-zinc-200 shadow-lg group-hover:block group-focus-within:block">
        {children}
      </span>
    </span>
  );
}

export function Field({ k, v }: { k: string; v: ReactNode }) {
  return (
    <div className="flex justify-between gap-3 border-b border-zinc-900 py-0.5 text-xs">
      <span className="text-zinc-500">{k}</span>
      <span className={`${tnum} text-right text-zinc-100`}>{v}</span>
    </div>
  );
}

export function Spinner({ label = "Loading" }: { label?: string }) {
  return (
    <div role="status" className="flex items-center gap-2 p-4 text-sm text-zinc-400">
      <span className="inline-block h-3 w-3 animate-spin rounded-full border-2 border-zinc-600 border-t-zinc-200" aria-hidden />
      {label}…
    </div>
  );
}

export function ErrorBox({ error, onRetry }: { error: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="rounded border border-rose-800 bg-rose-950/40 p-3 text-sm text-rose-200">
      <span className="font-semibold">Error:</span> {error}
      {onRetry && (
        <button onClick={onRetry} className="ml-3 rounded border border-rose-700 px-2 py-0.5 text-xs hover:bg-rose-900">
          Retry
        </button>
      )}
    </div>
  );
}

export function StreamBadge({ state }: { state: "connecting" | "open" | "disconnected" }) {
  const map = {
    open: ["● LIVE", "text-emerald-400"],
    connecting: ["○ CONNECTING", "text-zinc-400"],
    disconnected: ["✕ DISCONNECTED — reconnecting", "text-amber-400"],
  } as const;
  const [t, c] = map[state];
  return <span className={`text-[11px] font-semibold ${c}`} aria-live="polite">{t}</span>;
}

export const fmtVal = (v: unknown) => (typeof v === "number" ? num(v, 6) : v == null ? "—" : String(v));

/** Normalise both evidence shapes: {source_table, source_id} (types.ts) and {source: {table, id}} (DB comment). */
export function normEvidence(e: unknown): Evidence | null {
  if (!e || typeof e !== "object") return null;
  const o = e as Record<string, unknown>;
  const src = (o.source ?? {}) as Record<string, unknown>;
  return {
    label: String(o.label ?? "?"),
    value: (o.value as number | string) ?? "—",
    source_table: String(o.source_table ?? src.table ?? "?"),
    source_id: String(o.source_id ?? src.id ?? "?"),
  };
}

/** Rows we have a page for become links; everything else is a labelled table#id reference. */
export function sourceHref(table: string, id: string): string | null {
  if (table === "runs") return `/runs/${id}`;
  if (table === "orders") return `/orders/${id}`;
  return `/history?table=${encodeURIComponent(table)}&id=${encodeURIComponent(id)}`;
}

export function SourceRef({ table, id }: { table: string; id: string }) {
  const href = sourceHref(table, id);
  const text = `${table}#${id}`;
  return href ? (
    <Link href={href} className="font-mono text-[11px] text-sky-400 underline-offset-2 hover:underline" title={`Source row: ${text}`}>
      {text}
    </Link>
  ) : (
    <code className="text-[11px] text-zinc-400">{text}</code>
  );
}

export function EvidenceList({ evidence }: { evidence: unknown[] | null | undefined }) {
  const rows = (evidence ?? []).map(normEvidence).filter((e): e is Evidence => !!e);
  if (!rows.length) return <p className="text-xs text-zinc-500">No evidence attached.</p>;
  return (
    <table className="w-full text-xs">
      <thead>
        <tr className="text-left text-zinc-500">
          <th className="py-0.5 font-normal">Fact</th>
          <th className="py-0.5 text-right font-normal">Value</th>
          <th className="py-0.5 pl-3 font-normal">Source</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((e, i) => (
          <tr key={i} className="border-t border-zinc-900">
            <td className="py-0.5 text-zinc-300">{e.label}</td>
            <td className={`${tnum} py-0.5 text-right text-zinc-100`}>
              <Link href={sourceHref(e.source_table, e.source_id) ?? "#"} className="hover:underline" title={`From ${e.source_table}#${e.source_id}`}>
                {fmtVal(e.value)}
              </Link>
            </td>
            <td className="py-0.5 pl-3">
              <SourceRef table={e.source_table} id={e.source_id} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** One check per line: ✓/✗ + name + value vs limit + detail. */
export function GateChecks({ checks, passed }: { checks: GateCheck[] | null | undefined; passed?: boolean }) {
  const list = checks ?? [];
  return (
    <div>
      {passed !== undefined && (
        <p className={`mb-1 text-sm font-bold ${passed ? "text-emerald-400" : "text-rose-400"}`}>
          {passed ? "✓ GATE PASSED" : "✗ GATE BLOCKED"} <span className="font-normal text-zinc-400">({list.filter((c) => c.passed).length}/{list.length} checks passed)</span>
        </p>
      )}
      <ul className="space-y-0.5 font-mono text-[11px]">
        {list.map((c) => (
          <li key={c.name} className="flex flex-wrap items-baseline gap-x-2 border-b border-zinc-900 py-0.5">
            <span className={c.passed ? "text-emerald-400" : "text-rose-400"} aria-label={c.passed ? "passed" : "failed"}>
              {c.passed ? "✓" : "✗"}
            </span>
            <span className="text-zinc-200">{c.name}</span>
            <span className={`${tnum} text-zinc-400`}>
              {fmtVal(c.value)} <span className="text-zinc-600">vs</span> {fmtVal(c.limit)}
            </span>
            <span className={c.passed ? "text-zinc-500" : "text-rose-300"}>{c.detail}</span>
          </li>
        ))}
        {!list.length && <li className="text-zinc-500">No checks recorded.</li>}
      </ul>
    </div>
  );
}

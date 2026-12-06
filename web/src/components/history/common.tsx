"use client";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { api } from "@/lib/api";

export interface Fetched<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  reload: () => void;
}

/** Minimal GET hook with loading/error state. `path` null = skip. */
export function useApi<T>(path: string | null): Fetched<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(path !== null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (path === null) return;
    let live = true;
    setLoading(true);
    setError(null);
    api<T>(path)
      .then((d) => live && setData(d))
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : String(e)))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, [path, tick]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { data, error, loading, reload };
}

export function isNetworkError(msg: string | null) {
  return !!msg && /failed to fetch|networkerror|load failed|ECONNREFUSED|502|503|504|Bad Gateway/i.test(msg);
}

/** Renders loading / error / disconnected / empty states, else children. */
export function State({ f, empty, isEmpty, children }: { f: Fetched<unknown>; empty: string; isEmpty?: boolean; children: ReactNode }) {
  if (f.loading && !f.data) return <p role="status" className="p-4 text-sm text-neutral-400">Loading…</p>;
  if (f.error) {
    const down = isNetworkError(f.error);
    return (
      <div role="alert" className="m-2 border border-red-700 bg-red-950/40 p-3 text-sm text-red-200">
        <strong>{down ? "DISCONNECTED" : "ERROR"}</strong>
        {": "}
        {down ? "cannot reach the API. " : ""}
        {f.error}{" "}
        <button onClick={f.reload} className="ml-2 border border-red-400 px-2 py-0.5 hover:bg-red-900 focus-visible:outline focus-visible:outline-2">Retry</button>
      </div>
    );
  }
  if (isEmpty) return <p className="p-4 text-sm text-neutral-400">{empty}</p>;
  return <>{children}</>;
}

export const th = "px-2 py-1 text-left text-xs font-medium uppercase tracking-wide text-neutral-400 border-b border-neutral-700 whitespace-nowrap";
export const td = "px-2 py-1 text-sm border-b border-neutral-800 tabular-nums align-top";
export const tableCls = "w-full border-collapse font-mono";
export const btn = "border border-neutral-600 bg-neutral-900 px-2 py-1 text-sm hover:bg-neutral-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400 disabled:opacity-40 disabled:cursor-not-allowed";
export const inputCls = "border border-neutral-600 bg-neutral-950 px-2 py-1 text-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400";

export function Json({ v }: { v: unknown }) {
  return <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all bg-neutral-950 p-2 text-xs text-neutral-300">{JSON.stringify(v, null, 2)}</pre>;
}

/** Word badge: text always carries the meaning, colour is secondary. */
export function Badge({ text, tone = "neutral" }: { text: string; tone?: "ok" | "warn" | "bad" | "neutral" }) {
  const c = { ok: "border-emerald-600 text-emerald-300", warn: "border-amber-500 text-amber-300", bad: "border-red-600 text-red-300", neutral: "border-neutral-600 text-neutral-300" }[tone];
  return <span className={`inline-block border px-1.5 text-xs uppercase ${c}`}>{text}</span>;
}

export function str(v: unknown): string {
  return v == null ? "—" : typeof v === "string" ? v : typeof v === "number" || typeof v === "boolean" ? String(v) : JSON.stringify(v);
}

export function rows<T>(d: unknown, ...keys: string[]): T[] {
  if (Array.isArray(d)) return d as T[];
  if (d && typeof d === "object") {
    for (const k of keys) {
      const v = (d as Record<string, unknown>)[k];
      if (Array.isArray(v)) return v as T[];
    }
  }
  return [];
}

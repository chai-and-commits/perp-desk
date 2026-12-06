"use client";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api } from "@/lib/api";
import { useEventStream, type StreamState } from "@/lib/sse";
import type { DeskEvent, DeskStatus } from "@/lib/types";

type Listener = (e: DeskEvent) => void;
interface Shell {
  status: DeskStatus | null;
  statusError: unknown;
  pending: number | null;
  stream: StreamState;
  refreshStatus: () => void;
  /** Subscribe to the single global SSE stream; returns unsubscribe. */
  subscribe: (fn: Listener) => () => void;
}
const Ctx = createContext<Shell | null>(null);

export function useShell(): Shell {
  const v = useContext(Ctx);
  if (!v) throw new Error("useShell outside ShellProvider");
  return v;
}

export function ShellProvider({ children, enabled = true }: { children: ReactNode; enabled?: boolean }) {
  const [status, setStatus] = useState<DeskStatus | null>(null);
  const [statusError, setStatusError] = useState<unknown>(null);
  const [pending, setPending] = useState<number | null>(null);
  const listeners = useRef(new Set<Listener>());

  const refreshStatus = useCallback(() => {
    api<DeskStatus>("/status").then((s) => { setStatus(s); setStatusError(null); }, setStatusError);
    api<unknown[]>("/approvals").then((a) => setPending(a.length), () => {});
  }, []);

  useEffect(() => {
    if (!enabled) return;
    refreshStatus();
    const t = setInterval(refreshStatus, 2000);
    return () => clearInterval(t);
  }, [enabled, refreshStatus]);

  const onEvent = useCallback((e: DeskEvent) => {
    if (e.type === "kill_switch" || e.type === "feed.status" || e.type.startsWith("approval") || e.type === "run.intent") refreshStatus();
    listeners.current.forEach((l) => l(e));
  }, [refreshStatus]);
  const stream = useEventStream(enabled ? "/api/stream" : null, onEvent);

  const subscribe = useCallback((fn: Listener) => {
    listeners.current.add(fn);
    return () => { listeners.current.delete(fn); };
  }, []);

  const value = useMemo(() => ({ status, statusError, pending, stream, refreshStatus, subscribe }),
    [status, statusError, pending, stream, refreshStatus, subscribe]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

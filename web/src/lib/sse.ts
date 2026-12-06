"use client";
import { useEffect, useRef, useState } from "react";
import type { DeskEvent } from "./types";

/** SSE goes straight to the API: the Next.js rewrite proxy buffers streamed responses, which made live
 * views look frozen. The session cookie is host-scoped (localhost), so it is sent to :8000 as well, and the API's
 * CORS allows this origin with credentials. Override with NEXT_PUBLIC_STREAM_BASE; set it to "" to use the proxy. */
function streamUrl(path: string): string {
  const env = process.env.NEXT_PUBLIC_STREAM_BASE;
  if (env !== undefined) return env + path;
  if (typeof window === "undefined") return path;
  const { protocol, hostname, port } = window.location;
  return port === "3000" ? `${protocol}//${hostname}:8000${path}` : path;
}

export type StreamState = "connecting" | "open" | "disconnected";

/** Subscribe to an SSE endpoint (e.g. "/api/stream"). EventSource reconnects on its own. */
export function useEventStream(url: string | null, onEvent: (e: DeskEvent) => void): StreamState {
  const [state, setState] = useState<StreamState>("connecting");
  const cb = useRef(onEvent);
  cb.current = onEvent;
  useEffect(() => {
    if (!url) return;
    const es = new EventSource(streamUrl(url), { withCredentials: true });
    es.onopen = () => setState("open");
    es.onerror = () => setState("disconnected");
    es.onmessage = (m) => {
      try {
        cb.current(JSON.parse(m.data));
      } catch {}
    };
    return () => es.close();
  }, [url]);
  return state;
}

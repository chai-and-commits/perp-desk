"use client";
import { useEffect, useRef, useState } from "react";
import type { DeskEvent } from "./types";

export type StreamState = "connecting" | "open" | "disconnected";

/** Subscribe to an SSE endpoint (e.g. "/api/stream"). EventSource reconnects on its own. */
export function useEventStream(url: string | null, onEvent: (e: DeskEvent) => void): StreamState {
  const [state, setState] = useState<StreamState>("connecting");
  const cb = useRef(onEvent);
  cb.current = onEvent;
  useEffect(() => {
    if (!url) return;
    const es = new EventSource(url, { withCredentials: true });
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

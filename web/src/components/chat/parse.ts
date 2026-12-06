// SSE parsing + chat event types (no deps). Handles chunks split anywhere.
export interface Source { kind: "run" | "order" | "row"; id: string | number; label?: string; href?: string }
export interface GatePreviewCheck { name: string; passed: boolean; detail?: string }
export type ChatEvent =
  | { type: "token"; text: string }
  | { type: "tool_call"; name: string; args?: unknown }
  | { type: "tool_result"; name: string; result?: unknown; sources?: Source[] }
  | { type: "confirm"; token: string; action: string; summary: string; params?: Record<string, unknown>; gate_preview?: unknown }
  | { type: "done" }
  | { type: "error"; message?: string; detail?: string };

export class SseParser {
  private buf = "";
  private dec = new TextDecoder();
  /** Feed raw bytes; returns the complete events parsed so far. */
  push(chunk: Uint8Array | string, flush = false): ChatEvent[] {
    this.buf += typeof chunk === "string" ? chunk : this.dec.decode(chunk, { stream: !flush });
    this.buf = this.buf.replace(/\r\n?/g, "\n");
    const out: ChatEvent[] = [];
    let idx: number;
    while ((idx = this.buf.indexOf("\n\n")) >= 0) {
      const block = this.buf.slice(0, idx);
      this.buf = this.buf.slice(idx + 2);
      const ev = parseBlock(block);
      if (ev) out.push(ev);
    }
    if (flush && this.buf.trim()) {
      const ev = parseBlock(this.buf);
      this.buf = "";
      if (ev) out.push(ev);
    }
    return out;
  }
}

function parseBlock(block: string): ChatEvent | null {
  const data = block
    .split("\n")
    .filter((l) => l.startsWith("data:"))
    .map((l) => l.slice(5).replace(/^ /, ""))
    .join("\n");
  if (!data) return null;
  try {
    const j = JSON.parse(data);
    return j && typeof j.type === "string" ? (j as ChatEvent) : null;
  } catch {
    return null;
  }
}

export function sourceHref(s: Source): string | null {
  if (s.kind === "run") return `/runs/${s.id}`;
  if (s.kind === "order") return `/history?tab=orders&id=${encodeURIComponent(String(s.id))}`;
  return s.href ?? null;
}

export function normalizeChecks(gp: unknown): GatePreviewCheck[] {
  const arr = Array.isArray(gp)
    ? gp
    : gp && typeof gp === "object" && Array.isArray((gp as { checks?: unknown }).checks)
      ? (gp as { checks: unknown[] }).checks
      : [];
  return arr
    .filter((c): c is Record<string, unknown> => !!c && typeof c === "object")
    .map((c) => ({ name: String(c.name ?? "check"), passed: Boolean(c.passed), detail: c.detail != null ? String(c.detail) : undefined }));
}

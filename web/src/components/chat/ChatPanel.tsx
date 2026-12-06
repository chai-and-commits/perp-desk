"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import ConfirmCard, { type CardState, type ConfirmData } from "./ConfirmCard";
import Markdown from "./Markdown";
import { SseParser, sourceHref, type ChatEvent, type Source } from "./parse";

type Part =
  | { kind: "text"; text: string }
  | { kind: "tool"; id: string; name: string; args?: unknown; done: boolean; result?: unknown; sources?: Source[] }
  | { kind: "confirm"; id: string; data: ConfirmData; issuedAt: number; state: CardState };
interface Msg { id: string; role: "user" | "assistant"; parts: Part[]; error?: string }

const STORE_KEY = "perp-desk-chat-v1";
const SUGGESTIONS = [
  "What is my exposure and what has funding cost me?",
  "How does BTC funding compare with last week?",
  "Run an analysis on SOL",
  "Cut my ETH position in half",
  "Kill everything",
];
const uid = () => Math.random().toString(36).slice(2, 10);
const textOf = (m: Msg) => m.parts.filter((p): p is Extract<Part, { kind: "text" }> => p.kind === "text").map((p) => p.text).join("");

function load(): Msg[] {
  try {
    const raw = sessionStorage.getItem(STORE_KEY);
    const msgs = raw ? (JSON.parse(raw) as Msg[]) : [];
    // Anything that was mid-flight when the page went away can no longer finish.
    return msgs.map((m) => ({
      ...m,
      parts: m.parts.map((p) => {
        if (p.kind === "tool" && !p.done) return { ...p, done: true };
        if (p.kind === "confirm" && (p.state.status === "confirming" || p.state.status === "cancelling"))
          return { ...p, state: { status: "failed", message: "Interrupted; check History before retrying." } as CardState };
        return p;
      }),
    }));
  } catch {
    return [];
  }
}

function ToolChip({ p }: { p: Extract<Part, { kind: "tool" }> }) {
  const [open, setOpen] = useState(false);
  if (!p.done) {
    return <div className="inline-flex items-center gap-1 rounded-full border border-neutral-500/40 px-2 py-0.5 font-mono text-xs opacity-80"><span className="animate-pulse">●</span> calling {p.name}…</div>;
  }
  const hasBody = p.result !== undefined || (p.sources?.length ?? 0) > 0;
  return (
    <div className="rounded border border-neutral-500/40 text-xs">
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} disabled={!hasBody}
        className="flex w-full items-center gap-1 px-2 py-0.5 text-left font-mono">
        <span aria-hidden>{open ? "▾" : "▸"}</span> {p.name} <span className="opacity-60">result{p.sources?.length ? ` · ${p.sources.length} source${p.sources.length > 1 ? "s" : ""}` : ""}</span>
      </button>
      {open && (
        <div className="space-y-1 border-t border-neutral-500/30 p-2">
          {p.sources && p.sources.length > 0 && (
            <ul className="flex flex-wrap gap-1">
              {p.sources.map((s, i) => {
                const href = sourceHref(s);
                const label = s.label || `${s.kind} ${s.id}`;
                return (
                  <li key={i}>
                    {href ? <a href={href} className="rounded bg-sky-500/15 px-1.5 py-0.5 text-sky-700 underline dark:text-sky-300">{label}</a> : <span className="rounded bg-neutral-500/15 px-1.5 py-0.5">{label}</span>}
                  </li>
                );
              })}
            </ul>
          )}
          {p.result !== undefined && (
            <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all font-mono tabular-nums opacity-80">
              {typeof p.result === "string" ? p.result : JSON.stringify(p.result, null, 2)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

export default function ChatPanel() {
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [hydrated, setHydrated] = useState(false);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  useEffect(() => {
    setMsgs(load());
    setHydrated(true);
    inputRef.current?.focus();
    return () => abortRef.current?.abort();
  }, []);
  useEffect(() => {
    if (!hydrated) return;
    try { sessionStorage.setItem(STORE_KEY, JSON.stringify(msgs)); } catch {}
  }, [msgs, hydrated]);
  useEffect(() => {
    if (stick.current) endRef.current?.scrollIntoView({ block: "end" });
  }, [msgs]);

  const patchLast = useCallback((fn: (m: Msg) => Msg) => {
    setMsgs((all) => (all.length ? [...all.slice(0, -1), fn(all[all.length - 1])] : all));
  }, []);

  const applyEvent = useCallback((ev: ChatEvent) => {
    patchLast((m) => {
      const parts = [...m.parts];
      switch (ev.type) {
        case "token": {
          const last = parts[parts.length - 1];
          if (last?.kind === "text") parts[parts.length - 1] = { kind: "text", text: last.text + ev.text };
          else parts.push({ kind: "text", text: ev.text });
          break;
        }
        case "tool_call":
          parts.push({ kind: "tool", id: uid(), name: ev.name, args: ev.args, done: false });
          break;
        case "tool_result": {
          const i = parts.map((p) => p.kind === "tool" && !p.done && p.name === ev.name).lastIndexOf(true);
          const done = { done: true as const, result: ev.result, sources: ev.sources };
          if (i >= 0) parts[i] = { ...(parts[i] as Extract<Part, { kind: "tool" }>), ...done };
          else parts.push({ kind: "tool", id: uid(), name: ev.name, ...done });
          break;
        }
        case "confirm":
          parts.push({ kind: "confirm", id: uid(), issuedAt: Date.now(), state: { status: "pending" },
            data: { token: ev.token, action: ev.action, summary: ev.summary, params: ev.params, gate_preview: ev.gate_preview } });
          break;
        case "error":
          return { ...m, parts, error: ev.message ?? ev.detail ?? "The assistant reported an error." };
        default:
          break;
      }
      return { ...m, parts };
    });
  }, [patchLast]);

  const send = useCallback(async (raw: string) => {
    const text = raw.trim();
    if (!text || busy) return;
    const history = [...msgs, { id: "", role: "user" as const, parts: [{ kind: "text" as const, text }] }]
      .map((m) => ({ role: m.role, content: textOf(m) }))
      .filter((m) => m.content);
    setMsgs((all) => [...all, { id: uid(), role: "user", parts: [{ kind: "text", text }] }, { id: uid(), role: "assistant", parts: [] }]);
    setInput("");
    setBusy(true);
    stick.current = true;
    const ac = new AbortController();
    abortRef.current = ac;
    let finished = false;
    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
        body: JSON.stringify({ messages: history }),
        signal: ac.signal,
      });
      if (res.status === 401) { window.location.href = "/login"; return; }
      if (!res.ok || !res.body) {
        let detail = res.statusText;
        try { const b = await res.json(); detail = typeof b.detail === "string" ? b.detail : detail; } catch {}
        throw new Error(`Chat unavailable (${res.status}${detail ? `: ${detail}` : ""})`);
      }
      const reader = res.body.getReader();
      const parser = new SseParser();
      for (;;) {
        const { done, value } = await reader.read();
        const events = done ? parser.push("", true) : parser.push(value);
        for (const ev of events) {
          if (ev.type === "done") finished = true;
          applyEvent(ev);
          if (ev.type === "error") finished = true;
        }
        if (done) break;
      }
      if (!finished) patchLast((m) => ({ ...m, error: "Disconnected before the reply finished." }));
    } catch (e) {
      if (ac.signal.aborted) { /* user pressed Stop; keep partial reply */ }
      else patchLast((m) => ({ ...m, error: e instanceof Error ? e.message : "Connection lost." }));
    } finally {
      // Tool chips that never got a result should not spin forever.
      patchLast((m) => ({ ...m, parts: m.parts.map((p) => (p.kind === "tool" && !p.done ? { ...p, done: true } : p)) }));
      abortRef.current = null;
      setBusy(false);
      inputRef.current?.focus();
    }
  }, [busy, msgs, applyEvent, patchLast]);

  const setCard = useCallback((msgId: string, partId: string, state: CardState) => {
    setMsgs((all) => all.map((m) => m.id !== msgId ? m : { ...m, parts: m.parts.map((p) => p.kind === "confirm" && p.id === partId ? { ...p, state } : p) }));
  }, []);

  const clear = () => { abortRef.current?.abort(); setMsgs([]); inputRef.current?.focus(); };

  return (
    <section aria-label="Chat copilot" className="flex h-full min-h-0 flex-col text-sm">
      <div className="flex items-center justify-between border-b border-neutral-500/30 px-3 py-2">
        <h2 className="font-semibold">Copilot</h2>
        <button type="button" onClick={clear} disabled={msgs.length === 0} className="text-xs underline opacity-70 hover:opacity-100 disabled:no-underline disabled:opacity-30">New chat</button>
      </div>
      <div ref={listRef} role="log" aria-live="polite" aria-busy={busy} className="min-h-0 flex-1 space-y-3 overflow-y-auto px-3 py-3"
        onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60; }}>
        {hydrated && msgs.length === 0 && (
          <div className="space-y-2">
            <p className="opacity-70">Ask about positions, funding, runs, or request an action. Writes always need a button confirmation.</p>
            <ul className="space-y-1">
              {SUGGESTIONS.map((s) => (
                <li key={s}>
                  <button type="button" onClick={() => send(s)} className="w-full rounded border border-neutral-500/40 px-2 py-1.5 text-left hover:bg-neutral-500/10">{s}</button>
                </li>
              ))}
            </ul>
          </div>
        )}
        {msgs.map((m, mi) => {
          const last = mi === msgs.length - 1;
          const waiting = busy && last && m.role === "assistant" && m.parts.length === 0;
          return (
            <div key={m.id} className={m.role === "user" ? "flex justify-end" : "flex justify-start"}>
              <div className={`max-w-[92%] space-y-2 rounded-lg px-3 py-2 ${m.role === "user" ? "whitespace-pre-wrap bg-sky-600 text-white" : "bg-neutral-500/15"}`}>
                {waiting && <span className="animate-pulse opacity-70">Thinking…</span>}
                {m.parts.map((p, i) =>
                  p.kind === "text" ? (m.role === "user" ? <span key={i}>{p.text}</span> : <Markdown key={i} text={p.text} />)
                  : p.kind === "tool" ? <ToolChip key={p.id} p={p} />
                  : <ConfirmCard key={p.id} data={p.data} issuedAt={p.issuedAt} state={p.state} onState={(s) => setCard(m.id, p.id, s)} />,
                )}
                {m.error && (
                  <div role="alert" className="rounded border border-red-500/50 bg-red-500/10 px-2 py-1 text-xs text-red-700 dark:text-red-300">{m.error}</div>
                )}
                {!busy && last && m.role === "assistant" && m.parts.length === 0 && !m.error && <span className="text-xs opacity-60">(stopped)</span>}
              </div>
            </div>
          );
        })}
        <div ref={endRef} />
      </div>
      <form className="border-t border-neutral-500/30 p-2" onSubmit={(e) => { e.preventDefault(); send(input); }}>
        <div className="flex items-end gap-2">
          <textarea ref={inputRef} value={input} rows={2} onChange={(e) => setInput(e.target.value)} aria-label="Message"
            placeholder="Ask the desk… (Enter to send, Shift+Enter for newline)"
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(input); } }}
            className="min-h-0 flex-1 resize-none rounded border border-neutral-500/50 bg-transparent px-2 py-1.5 focus:outline-2 focus:outline-sky-500" />
          {busy ? (
            <button type="button" onClick={() => abortRef.current?.abort()} className="rounded border border-red-500/60 px-3 py-1.5 text-red-600 dark:text-red-400">Stop</button>
          ) : (
            <button type="submit" disabled={!input.trim()} className="rounded bg-sky-600 px-3 py-1.5 text-white disabled:opacity-40">Send</button>
          )}
        </div>
      </form>
    </section>
  );
}

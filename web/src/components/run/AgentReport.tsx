"use client";
// Renders an agent's structured output (schemas in backend/desk/agents/schemas.py) without trusting its shape:
// known fields get a readable layout, anything else falls back to JSON.
import type { AgentStep } from "@/lib/types";
import { num, pct, usd } from "@/lib/format";
import { tnum } from "./primitives";

type O = Record<string, unknown>;
const isObj = (v: unknown): v is O => !!v && typeof v === "object" && !Array.isArray(v);
const n = (v: unknown) => (typeof v === "number" ? v : typeof v === "string" && v !== "" && !isNaN(+v) ? +v : null);

export function FactIds({ ids }: { ids: unknown }) {
  if (!Array.isArray(ids) || !ids.length) return null;
  return (
    <span className="ml-1 inline-flex flex-wrap gap-1 align-middle">
      {ids.map((f) => (
        <code key={String(f)} title={`Fact ${f} from this run's fact sheet (stored data row)`} className="rounded bg-zinc-800 px-1 text-[10px] text-sky-300">
          {String(f)}
        </code>
      ))}
    </span>
  );
}

function Conf({ label, v }: { label: string; v: unknown }) {
  const x = n(v);
  if (x == null) return null;
  return (
    <span className={`${tnum} text-xs text-zinc-300`}>
      {label} <b>{pct(x, 0)}</b>
    </span>
  );
}

function StanceWord({ v }: { v: unknown }) {
  if (typeof v !== "string") return null;
  const up = ["bullish", "long", "approve"].includes(v);
  const down = ["bearish", "short", "reject"].includes(v);
  return (
    <span className={`text-xs font-bold uppercase ${up ? "text-emerald-400" : down ? "text-rose-400" : "text-zinc-300"}`}>
      {up ? "▲ " : down ? "▼ " : "■ "}
      {v.replace("_", " ")}
    </span>
  );
}

export default function AgentReport({ step, liveText }: { step: AgentStep | undefined; liveText?: string }) {
  if (!step) return <p className="text-xs text-zinc-500">Not started yet.</p>;
  const o = step.output;
  if (!isObj(o)) {
    return (
      <div className="space-y-1">
        {step.status === "running" && <p className="text-xs text-sky-300">◐ Thinking…</p>}
        {(liveText || step.raw_text) && <pre className="max-h-64 overflow-auto whitespace-pre-wrap text-[11px] text-zinc-400">{liveText || step.raw_text}</pre>}
        {step.status === "failed" && <p className="text-xs text-rose-300">✗ This agent failed{(step as AgentStep & { error?: string }).error ? `: ${(step as AgentStep & { error?: string }).error}` : "."}</p>}
        {!liveText && !step.raw_text && step.status !== "running" && step.status !== "failed" && <p className="text-xs text-zinc-500">No output.</p>}
      </div>
    );
  }
  const known = new Set<string>();
  const take = (k: string) => (known.add(k), o[k]);

  const stance = take("stance") ?? take("direction") ?? take("decision") ?? take("action");
  const conf = take("confidence") ?? take("conviction");
  const keyPoints = take("key_points");
  const risks = take("risks");
  const argument = take("argument");
  const factIds = take("fact_ids") ?? take("decisive_facts");
  const concede = take("concede");
  const text = take("rationale") ?? take("reasoning") ?? take("reason") ?? take("no_trade_reason");
  const notional = take("suggested_notional") ?? take("notional_usd");
  const intent = take("intent");
  const rest = Object.fromEntries(Object.entries(o).filter(([k]) => !known.has(k)));

  return (
    <div className="space-y-2 text-xs">
      <div className="flex flex-wrap items-center gap-3">
        <StanceWord v={stance} />
        <Conf label="confidence" v={conf} />
        {n(notional) != null && <span className={`${tnum} text-zinc-300`}>size <b>{usd(n(notional))}</b></span>}
        {concede === true && <span className="rounded border border-amber-600 px-1 text-[10px] text-amber-300">CONCEDES</span>}
      </div>
      {typeof argument === "string" && (
        <p className="text-zinc-200">
          {argument}
          <FactIds ids={factIds} />
        </p>
      )}
      {typeof text === "string" && (
        <p className="text-zinc-200">
          {text}
          {typeof argument !== "string" && <FactIds ids={factIds} />}
        </p>
      )}
      {Array.isArray(keyPoints) && keyPoints.length > 0 && (
        <div>
          <p className="text-[10px] uppercase tracking-wider text-zinc-500">Key points</p>
          <ul className="list-disc space-y-0.5 pl-4 text-zinc-200">
            {keyPoints.map((kp, i) => (
              <li key={i}>
                {isObj(kp) ? String(kp.text ?? "") : String(kp)}
                {isObj(kp) && <FactIds ids={kp.fact_ids} />}
              </li>
            ))}
          </ul>
        </div>
      )}
      {Array.isArray(risks) && risks.length > 0 && (
        <div>
          <p className="text-[10px] uppercase tracking-wider text-zinc-500">Risks</p>
          <ul className="list-disc pl-4 text-zinc-300">
            {risks.map((r, i) => (
              <li key={i}>{String(r)}</li>
            ))}
          </ul>
        </div>
      )}
      {isObj(intent) && (
        <p className={`${tnum} text-zinc-300`}>
          Proposes {String(intent.side ?? "").toUpperCase()} {String(intent.symbol ?? "")} {usd(n(intent.notional_usd))} @ {String(intent.order_type ?? "")}{" "}
          {n(intent.limit_price) != null ? num(n(intent.limit_price), 6) : ""} · {num(n(intent.leverage), 2)}x — see Order intent below.
        </p>
      )}
      {Object.keys(rest).length > 0 && <pre className="max-h-48 overflow-auto rounded bg-zinc-900 p-2 text-[11px] text-zinc-400">{JSON.stringify(rest, null, 2)}</pre>}
    </div>
  );
}

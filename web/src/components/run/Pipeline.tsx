"use client";
import type { AgentStep } from "@/lib/types";
import { num, usd } from "@/lib/format";
import { tnum } from "./primitives";

export type AgentStatus = "pending" | "running" | "done" | "failed" | "repaired";

export const STATUS: Record<AgentStatus, { icon: string; text: string; cls: string }> = {
  pending: { icon: "○", text: "pending", cls: "text-zinc-500 border-zinc-800" },
  running: { icon: "◐", text: "running", cls: "text-sky-300 border-sky-700 animate-pulse" },
  done: { icon: "✓", text: "done", cls: "text-emerald-300 border-emerald-800" },
  failed: { icon: "✗", text: "failed", cls: "text-rose-300 border-rose-700" },
  repaired: { icon: "↻", text: "repaired", cls: "text-amber-300 border-amber-700" },
};

export const normStatus = (s: string | undefined): AgentStatus =>
  s === "running" || s === "done" || s === "failed" || s === "repaired" ? s : s ? "done" : "pending";

interface StageDef {
  key: string;
  title: string;
  hint: string;
  expected: string[]; // placeholder agent names shown as pending before any step arrives
}

export const STAGES: StageDef[] = [
  { key: "analysts", title: "1 · Analysts ×3", hint: "Run in parallel, each reads stored market data as of the run time", expected: ["analyst 1", "analyst 2", "analyst 3"] },
  { key: "debate", title: "2 · Bull vs Bear", hint: "Debate rounds, then the Research Manager picks a direction", expected: ["bull", "bear", "research_manager"] },
  { key: "trader", title: "3 · Trader", hint: "Writes a typed order intent, or an explicit NO TRADE", expected: ["trader"] },
  { key: "risk_debate", title: "4 · Risk debate ×3", hint: "Aggressive / neutral / conservative views on size", expected: ["risk 1", "risk 2", "risk 3"] },
  { key: "portfolio_manager", title: "5 · Portfolio Manager", hint: "Approve, resize or reject the intent", expected: ["portfolio_manager"] },
];

export interface AgentNode {
  id: string; // stage:agent
  stage: string;
  agent: string;
  status: AgentStatus;
  steps: AgentStep[]; // all rounds, ascending
  model: string | null;
  tokens: number;
  cost: number;
  latency: number | null;
}

/** Collapse rounds of the same agent into one node; fill missing expected slots with pending placeholders. */
export function buildNodes(steps: AgentStep[]): Record<string, AgentNode[]> {
  const out: Record<string, AgentNode[]> = {};
  for (const st of STAGES) {
    const mine = steps.filter((s) => s.stage === st.key);
    const byAgent = new Map<string, AgentStep[]>();
    for (const s of mine) byAgent.set(s.agent, [...(byAgent.get(s.agent) ?? []), s]);
    const nodes: AgentNode[] = [...byAgent.entries()].map(([agent, ss]) => {
      ss.sort((a, b) => a.round - b.round || a.id - b.id);
      const last = ss[ss.length - 1];
      return {
        id: `${st.key}:${agent}`,
        stage: st.key,
        agent,
        status: normStatus(ss.some((s) => s.status === "running") ? "running" : last.status),
        steps: ss,
        model: last.model,
        tokens: ss.reduce((a, s) => a + Number(s.tokens_in) + Number(s.tokens_out), 0),
        cost: ss.reduce((a, s) => a + Number(s.cost_usd), 0),
        latency: ss.reduce<number | null>((a, s) => (s.latency_ms == null ? a : (a ?? 0) + s.latency_ms), null),
      };
    });
    // Named placeholders (bull/bear/...) are matched by name; numbered ones just pad the count.
    for (const name of st.expected) {
      const numbered = /\d$/.test(name);
      if (numbered ? nodes.length < st.expected.length : !byAgent.has(name)) {
        nodes.push({ id: `${st.key}:${name}`, stage: st.key, agent: name, status: "pending", steps: [], model: null, tokens: 0, cost: 0, latency: null });
      }
    }
    out[st.key] = nodes;
  }
  return out;
}

const pretty = (a: string) => a.replace(/_/g, " ");

function AgentCard({ node, selected, onSelect }: { node: AgentNode; selected: boolean; onSelect: () => void }) {
  const s = STATUS[node.status];
  const rounds = node.steps.length > 1 ? ` · ${node.steps.length} rounds` : "";
  return (
    <button
      type="button"
      onClick={onSelect}
      disabled={node.status === "pending" && !node.steps.length}
      aria-expanded={selected}
      className={`w-full rounded border bg-zinc-900/70 px-2 py-1.5 text-left text-[11px] outline-none focus-visible:ring-1 focus-visible:ring-sky-500 disabled:cursor-default ${s.cls} ${selected ? "ring-1 ring-sky-400" : ""}`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="truncate font-semibold capitalize text-zinc-100">{pretty(node.agent)}</span>
        <span className="shrink-0">
          {s.icon} {s.text}
        </span>
      </div>
      <div className={`mt-0.5 flex flex-wrap gap-x-2 text-[10px] text-zinc-500 ${tnum}`}>
        <span className="truncate">{node.model ?? "—"}</span>
        <span>{num(node.tokens, 0)} tok</span>
        <span>{usd(node.cost, 4)}</span>
        <span>{node.latency == null ? "—" : `${(node.latency / 1000).toFixed(1)}s`}</span>
        <span>{rounds}</span>
      </div>
    </button>
  );
}

function Arrow() {
  return (
    <li aria-hidden className="hidden items-center justify-center text-zinc-600 xl:flex">
      →
    </li>
  );
}

export default function Pipeline({
  nodes,
  selected,
  onSelect,
  gate,
  orderLabel,
}: {
  nodes: Record<string, AgentNode[]>;
  selected: string | null;
  onSelect: (id: string) => void;
  gate: { status: AgentStatus; text: string };
  orderLabel: { status: AgentStatus; text: string };
}) {
  return (
    <ol className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-[1fr_auto_1fr_auto_1fr_auto_1fr_auto_1fr_auto_0.8fr_auto_0.8fr]" aria-label="Agent pipeline">
      {STAGES.map((st) => (
        <PipelineStage key={st.key} title={st.title} hint={st.hint} last={false}>
          {nodes[st.key]?.map((n) => (
            <AgentCard key={n.id} node={n} selected={selected === n.id} onSelect={() => onSelect(n.id)} />
          ))}
        </PipelineStage>
      ))}
      <PipelineStage title="Risk gate (code)" hint="Plain code, no LLM. Can always say no." last={false}>
        <div className={`rounded border bg-zinc-900/70 px-2 py-1.5 text-[11px] ${STATUS[gate.status].cls}`}>
          {STATUS[gate.status].icon} {gate.text}
        </div>
      </PipelineStage>
      <PipelineStage title="Order" hint="Sent to the venue only after the gate (and a human, in approval mode)" last>
        <div className={`rounded border bg-zinc-900/70 px-2 py-1.5 text-[11px] ${STATUS[orderLabel.status].cls}`}>
          {STATUS[orderLabel.status].icon} {orderLabel.text}
        </div>
      </PipelineStage>
    </ol>
  );
}

function PipelineStage({ title, hint, children, last }: { title: string; hint: string; children: React.ReactNode; last: boolean }) {
  return (
    <>
      <li className="flex min-w-0 flex-col gap-1.5">
        <div title={hint} className="text-[10px] font-semibold uppercase tracking-wider text-zinc-400">
          {title}
        </div>
        {children}
      </li>
      {!last && <Arrow />}
    </>
  );
}

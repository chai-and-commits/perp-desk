"use client";
import Link from "next/link";
import { use, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import { num, ts, usd } from "@/lib/format";
import { useEventStream } from "@/lib/sse";
import type { AgentStep, DeskEvent, Intent, Run } from "@/lib/types";
import AgentReport from "@/components/run/AgentReport";
import ChopScore from "@/components/run/ChopScore";
import DebateView from "@/components/run/DebateView";
import IntentCard, { NoTradeBanner, type GateRow } from "@/components/run/IntentCard";
import Pipeline, { STAGES, buildNodes, type AgentStatus } from "@/components/run/Pipeline";
import { duration, statusLabel } from "@/components/run/RunsTable";
import { ErrorBox, NetworkBadge, Panel, Spinner, StreamBadge, tnum } from "@/components/run/primitives";

type RunRow = Run & { budget_usd?: number | null; budget_tokens?: number | null; error?: string | null; chop_score?: unknown; trigger?: string };
interface RunDetail { run: RunRow; steps: AgentStep[]; intent: Intent | null; gate: GateRow | null; chop_score?: unknown }

const TERMINAL = new Set(["completed", "no_trade", "failed", "budget_exceeded"]);
const keyOf = (s: { stage?: unknown; agent?: unknown; round?: unknown }) => `${s.stage}:${s.agent}:${Number(s.round ?? 0)}`;
const str = (v: unknown) => (typeof v === "string" ? v : null);

export default function RunPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [steps, setSteps] = useState<AgentStep[]>([]);
  const [live, setLive] = useState<Record<string, string>>({});
  const [err, setErr] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [noTradeReason, setNoTradeReason] = useState<string | null>(null);
  const [streamStatus, setStreamStatus] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const refetchTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const load = useCallback(async () => {
    try {
      const d = await api<RunDetail>(`/runs/${id}`);
      setDetail(d);
      // Server rows are the truth; keep optimistic (stream-only) steps the server hasn't persisted yet.
      setSteps((prev) => {
        const known = new Set(d.steps.map(keyOf));
        return [...d.steps, ...prev.filter((s) => s.id < 0 && !known.has(keyOf(s)))];
      });
      setErr(null);
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      if ((e as { status?: number }).status === 404) setNotFound(true);
      setErr(msg);
    }
  }, [id]);

  useEffect(() => {
    load();
  }, [load]);

  // Fallback: refresh every 4s while the run is in flight, in case a proxy buffers the event stream.
  const inFlight = detail ? !TERMINAL.has(detail.run.status) : true;
  useEffect(() => {
    if (!inFlight) return;
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, [inFlight, load]);

  const scheduleRefetch = useCallback(() => {
    if (refetchTimer.current) clearTimeout(refetchTimer.current);
    refetchTimer.current = setTimeout(load, 300);
  }, [load]);

  const upsert = useCallback((d: Record<string, unknown>, status: string) => {
    setSteps((prev) => {
      const k = keyOf(d);
      const i = prev.findIndex((s) => keyOf(s) === k);
      const base: AgentStep =
        i >= 0
          ? prev[i]
          : { id: -Date.now(), run_id: id, stage: String(d.stage), agent: String(d.agent), round: Number(d.round ?? 0), model: null, status, output: null, raw_text: null, tokens_in: 0, tokens_out: 0, cost_usd: 0, latency_ms: null };
      const merged = { ...base, ...(d as Partial<AgentStep>), status: str(d.status) ?? status, id: typeof d.id === "number" ? d.id : base.id };
      return i >= 0 ? prev.map((s, j) => (j === i ? merged : s)) : [...prev, merged];
    });
  }, [id]);

  const runStatus = streamStatus ?? detail?.run.status ?? "running";
  const terminal = TERMINAL.has(runStatus);

  const onEvent = useCallback(
    (e: DeskEvent) => {
      if (e.run_id && e.run_id !== id) return;
      const d = e.data ?? {};
      switch (e.type) {
        case "agent.started":
          upsert(d, "running");
          break;
        case "agent.token": {
          const text = str(d.text) ?? str(d.token) ?? str(d.delta) ?? "";
          if (!text) break;
          setLive((prev) => {
            let k = d.stage ? keyOf(d) : null;
            if (!k) {
              // Token events may carry only the agent name: attach to that agent's running step.
              const run = steps.find((s) => s.agent === d.agent && s.status === "running");
              k = run ? keyOf(run) : `?:${d.agent}:0`;
            }
            return { ...prev, [k]: (prev[k] ?? "") + text };
          });
          break;
        }
        case "agent.done":
          upsert(d, "done");
          scheduleRefetch();
          break;
        case "run.no_trade":
          setNoTradeReason(str(d.reason) ?? "No trade.");
          setStreamStatus("no_trade");
          scheduleRefetch();
          break;
        case "run.failed":
          setStreamStatus("failed");
          scheduleRefetch();
          break;
        case "run.completed":
          setStreamStatus(str(d.status) ?? "completed");
          scheduleRefetch();
          break;
        default:
          if (e.type.startsWith("run.") || e.type === "gate.result" || e.type === "order.update") scheduleRefetch();
      }
    },
    [id, upsert, scheduleRefetch, steps],
  );

  const stream = useEventStream(detail && !TERMINAL.has(detail.run.status) ? `/api/runs/${id}/stream` : null, onEvent);
  const nodes = useMemo(() => buildNodes(steps), [steps]);

  if (notFound) return <Shell><ErrorBox error={`Run ${id} not found.`} /></Shell>;
  if (!detail) return <Shell>{err ? <ErrorBox error={err} onRetry={load} /> : <Spinner label="Loading run" />}</Shell>;

  const { run, intent, gate } = detail;
  const chop = detail.chop_score ?? run.chop_score;
  const trader = steps.filter((s) => s.stage === "trader").pop();
  const traderReason = trader && trader.output && typeof trader.output === "object" ? str((trader.output as Record<string, unknown>).no_trade_reason) : null;
  const pmRejected = intent?.pm_decision === "reject";
  const isNoTrade = run.outcome === "no_trade" || runStatus === "no_trade" || !!noTradeReason || pmRejected;
  const ntReason = noTradeReason ?? traderReason ?? (pmRejected ? `Portfolio Manager rejected: ${intent?.pm_reason ?? ""}` : null) ?? run.error ?? null;

  const stepTokens = steps.reduce((a, s) => a + Number(s.tokens_in) + Number(s.tokens_out), 0);
  const stepCost = steps.reduce((a, s) => a + Number(s.cost_usd), 0);
  const tokens = Math.max(Number(run.tokens_in) + Number(run.tokens_out), stepTokens);
  const cost = Math.max(Number(run.cost_usd), stepCost);

  const pmDone = nodes.portfolio_manager?.some((n) => n.status === "done" || n.status === "repaired");
  const gateNode: { status: AgentStatus; text: string } = gate
    ? gate.passed
      ? { status: "done", text: "passed" }
      : { status: "failed", text: "blocked" }
    : isNoTrade
      ? { status: "pending", text: "not needed" }
      : pmDone
        ? { status: "running", text: "checking" }
        : { status: "pending", text: "pending" };
  const orderNode: { status: AgentStatus; text: string } = gate?.order_id
    ? { status: "done", text: `order ${gate.order_id.slice(0, 8)}` }
    : intent?.status === "pending_approval"
      ? { status: "running", text: "awaiting human approval" }
      : isNoTrade || (gate && !gate.passed)
        ? { status: "pending", text: "no order" }
        : { status: "pending", text: "pending" };

  const sel = selected ? Object.values(nodes).flat().find((n) => n.id === selected) : undefined;
  const st = statusLabel(runStatus);
  const budgetPct = run.budget_usd ? cost / Number(run.budget_usd) : null;

  return (
    <Shell>
      <div className="flex flex-wrap items-center gap-3">
        <Link href="/runs" className="text-xs text-sky-400 hover:underline">← Runs</Link>
        <h1 className="text-lg font-semibold">
          {run.symbol} analysis <span className="font-mono text-xs text-zinc-500">{run.id}</span>
        </h1>
        <NetworkBadge network={run.network} />
        <span className={`text-sm font-semibold ${st.cls}`}>{st.icon} {st.text}</span>
        <span className="ml-auto">{terminal ? <span className="text-[11px] text-zinc-500">Run finished — not streaming</span> : <StreamBadge state={stream} />}</span>
      </div>
      {err && <ErrorBox error={`Refresh failed: ${err}`} onRetry={load} />}
      {stream === "disconnected" && !terminal && (
        <p role="alert" className="rounded border border-amber-700 bg-amber-950/30 px-3 py-1.5 text-xs text-amber-200">
          Live stream disconnected — reconnecting automatically. Data shown may be behind; <button onClick={load} className="underline">reload now</button>.
        </p>
      )}

      <Panel title="Run totals">
        <div className={`flex flex-wrap gap-x-6 gap-y-1 text-xs ${tnum}`}>
          <span><span className="text-zinc-500">As-of </span>{ts(run.as_of)}</span>
          <span><span className="text-zinc-500">Started </span>{ts(run.started_at)}</span>
          <span><span className="text-zinc-500">Duration </span>{duration(run.started_at, run.finished_at)}</span>
          <span><span className="text-zinc-500">Model profile </span>{run.model_profile}</span>
          <span><span className="text-zinc-500">Tokens </span>{num(tokens, 0)}{run.budget_tokens ? ` / ${num(Number(run.budget_tokens), 0)} budget` : ""}</span>
          <span>
            <span className="text-zinc-500">Cost </span>{usd(cost, 4)}
            {run.budget_usd ? ` / ${usd(Number(run.budget_usd), 2)} budget (${((budgetPct ?? 0) * 100).toFixed(0)}% used)` : " (no budget set)"}
          </span>
        </div>
      </Panel>

      <ChopScore chop={chop} />

      <Panel title="Pipeline — click an agent to read its report">
        <Pipeline nodes={nodes} selected={selected} onSelect={(n) => setSelected((cur) => (cur === n ? null : n))} gate={gateNode} orderLabel={orderNode} />
        {sel && (
          <div className="mt-3 rounded border border-zinc-800 bg-zinc-900/40 p-3">
            <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
              {STAGES.find((s) => s.key === sel.stage)?.title} · <span className="capitalize text-zinc-200">{sel.agent.replace(/_/g, " ")}</span>
            </p>
            {sel.stage === "debate" ? (
              <DebateView steps={steps.filter((s) => s.stage === "debate")} sides={["bull", "bear"]} verdictAgent="research_manager" live={live} />
            ) : (
              <div className="space-y-3">
                {sel.steps.map((s) => (
                  <div key={keyOf(s)}>
                    {sel.steps.length > 1 && <p className="text-[10px] uppercase text-zinc-500">Round {s.round + 1}</p>}
                    <AgentReport step={s} liveText={live[keyOf(s)]} />
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </Panel>

      {runStatus === "failed" && <ErrorBox error={`Run failed${run.error ? `: ${run.error}` : "."} No order was placed.`} />}
      {runStatus === "budget_exceeded" && <ErrorBox error="Run stopped: token/cost budget exceeded. No order was placed." />}
      {isNoTrade && <NoTradeBanner reason={ntReason} />}
      {intent && <IntentCard intent={intent} gate={gate} />}
      {intent?.status === "pending_approval" && (
        <p className="text-sm text-amber-200">
          This order is waiting for a human. <Link href="/approvals" className="font-semibold text-sky-400 underline">Review it in Approvals →</Link>
        </p>
      )}
      {!intent && !isNoTrade && !terminal && <p className="text-xs text-zinc-500">The order intent will appear here once the Trader and Portfolio Manager finish.</p>}
    </Shell>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return <main className="min-h-screen bg-black mx-auto max-w-[110rem] space-y-3 p-4 text-zinc-200">{children}</main>;
}

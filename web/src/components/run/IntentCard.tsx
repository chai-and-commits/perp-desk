"use client";
import type { GateCheck, Intent } from "@/lib/types";
import { num, usd } from "@/lib/format";
import { EvidenceList, Field, GateChecks, NetworkBadge, Panel, SideWord } from "./primitives";

const px = (v: number | null | undefined) => (v == null ? "—" : num(Number(v), 6));

/** Every field of the OrderIntent, one per line. Shared by the run view and the approval ticket. */
export function IntentFields({ intent }: { intent: Intent }) {
  return (
    <div>
      <Field k="Symbol" v={<b>{intent.symbol}</b>} />
      <Field k="Side" v={<SideWord side={intent.side} />} />
      <Field k="Notional" v={usd(Number(intent.notional_usd))} />
      <Field k="Order type" v={intent.order_type.toUpperCase()} />
      <Field k="Limit price" v={px(intent.limit_px)} />
      <Field k="Leverage" v={`${num(Number(intent.leverage), 2)}x`} />
      <Field k="Stop loss" v={intent.stop_loss == null ? <span className="text-amber-300">none</span> : px(intent.stop_loss)} />
      <Field k="Take profit" v={px(intent.take_profit)} />
      <Field k="Reduce-only" v={intent.reduce_only ? "YES" : "no"} />
      <Field k="Time in force" v={intent.tif} />
      <div className="mt-2 space-y-1 text-xs">
        <p>
          <span className="text-zinc-500">Thesis: </span>
          <span className="text-zinc-200">{intent.thesis}</span>
        </p>
        <p>
          <span className="text-zinc-500">Invalidation: </span>
          <span className="text-zinc-200">{intent.invalidation}</span>
        </p>
      </div>
    </div>
  );
}

export function PmDecision({ intent }: { intent: Intent }) {
  if (!intent.pm_decision) return <p className="text-xs text-zinc-500">Portfolio Manager has not decided yet.</p>;
  const d = intent.pm_decision;
  const word = d === "approve" ? "✓ APPROVE" : d === "resize" ? "↕ RESIZE" : d === "reject" ? "✗ REJECT" : d.toUpperCase();
  const cls = d === "approve" ? "text-emerald-400" : d === "reject" ? "text-rose-400" : "text-amber-300";
  return (
    <div className="text-xs">
      <p className={`text-sm font-bold ${cls}`}>
        {word}
        {d === "resize" && intent.pm_notional != null && (
          <span className="ml-2 font-normal text-zinc-300 tabular-nums">
            {usd(Number(intent.notional_usd))} → {usd(Number(intent.pm_notional))}
          </span>
        )}
      </p>
      {intent.pm_reason && <p className="mt-1 text-zinc-300">{intent.pm_reason}</p>}
    </div>
  );
}

export interface GateRow { passed: boolean; checks: GateCheck[]; reason?: string | null; order_id?: string | null }

export default function IntentCard({ intent, gate }: { intent: Intent; gate: GateRow | null }) {
  return (
    <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
      <Panel title="Order intent (Trader)" right={<NetworkBadge network={intent.network} />}>
        <IntentFields intent={intent} />
        <p className="mt-2 text-[11px] text-zinc-500">Status: {intent.status.replace(/_/g, " ")}</p>
      </Panel>
      <Panel title="Evidence — every number traced to a stored row">
        <EvidenceList evidence={intent.evidence as unknown[] | null} />
      </Panel>
      <div className="space-y-3">
        <Panel title="Portfolio Manager decision">
          <PmDecision intent={intent} />
        </Panel>
        <Panel title="Risk gate verdict (code)">
          {gate ? (
            <>
              <GateChecks checks={gate.checks} passed={gate.passed} />
              {gate.order_id && <p className="mt-2 text-xs text-zinc-300">Order id: <a href={`/orders/${gate.order_id}`} className="font-mono text-sky-400 hover:underline">{gate.order_id}</a></p>}
            </>
          ) : (
            <p className="text-xs text-zinc-500">Gate has not run yet.</p>
          )}
        </Panel>
      </div>
    </div>
  );
}

export function NoTradeBanner({ reason }: { reason: string | null }) {
  return (
    <div role="status" className="rounded border-2 border-zinc-500 bg-zinc-900 p-5 text-center">
      <p className="text-4xl font-black tracking-widest text-zinc-100">■ NO TRADE</p>
      <p className="mt-2 text-sm text-zinc-300">{reason ?? "The desk decided not to trade on this run."}</p>
      <p className="mt-1 text-[11px] text-zinc-500">“No trade” is a valid outcome — nothing was sent to the venue.</p>
    </div>
  );
}

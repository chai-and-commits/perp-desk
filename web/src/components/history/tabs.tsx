"use client";
import Link from "next/link";
import { Fragment, useMemo, useState } from "react";
import { num, ts, usd } from "@/lib/format";
import type { Fill, Order, Run } from "@/lib/types";
import { Badge, Json, State, btn, inputCls, rows, tableCls, td, th, useApi } from "./common";

const n = (v: unknown) => (v == null || v === "" ? null : Number(v));

function outcomeWord(r: Run): { text: string; tone: "ok" | "warn" | "bad" | "neutral" } {
  const o = (r.outcome ?? "").toLowerCase();
  if (r.status === "failed" || o.includes("fail")) return { text: "FAILED", tone: "bad" };
  if (r.status === "running" || r.status === "pending") return { text: "RUNNING", tone: "neutral" };
  if (!o) return { text: r.status.toUpperCase(), tone: "neutral" };
  if (o.includes("no_trade") || o.includes("no trade")) return { text: "NO TRADE", tone: "neutral" };
  if (o.includes("reject") || o.includes("block")) return { text: "REJECTED", tone: "bad" };
  if (o.includes("approval") || o.includes("pending")) return { text: "AWAITING APPROVAL", tone: "warn" };
  if (o.includes("submit") || o.includes("fill") || o.includes("trade")) return { text: o.toUpperCase().replace(/_/g, " "), tone: "ok" };
  return { text: o.toUpperCase().replace(/_/g, " "), tone: "neutral" };
}

export function RunsTab() {
  const f = useApi<Run[]>("/runs?limit=100");
  const list = rows<Run>(f.data, "runs");
  return (
    <State f={f} empty="No runs yet." isEmpty={list.length === 0}>
      <table className={tableCls}>
        <caption className="sr-only">Runs</caption>
        <thead><tr>{["Started", "Run", "Symbol", "Network", "Outcome", "Profile", "Cost", "Tokens in/out"].map((h) => <th key={h} scope="col" className={th}>{h}</th>)}</tr></thead>
        <tbody>
          {list.map((r) => {
            const o = outcomeWord(r);
            return (
              <tr key={r.id}>
                <td className={td}>{ts(r.started_at)}</td>
                <td className={td}><Link href={`/runs/${r.id}`} className="underline text-sky-300 focus-visible:outline focus-visible:outline-2">{r.id.slice(0, 8)}</Link></td>
                <td className={td}>{r.symbol}</td>
                <td className={td}>{r.network}</td>
                <td className={td}><Badge text={o.text} tone={o.tone} /></td>
                <td className={td}>{r.model_profile}</td>
                <td className={td}>{usd(n(r.cost_usd), 4)}</td>
                <td className={td}>{num(r.tokens_in, 0)} / {num(r.tokens_out, 0)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </State>
  );
}

type RunPM = Run & { pm_decision?: string | null; pm_reason?: string | null };

/** Decisions: derived from runs (outcome + PM decision when the run row carries it). */
export function DecisionsTab() {
  const f = useApi<RunPM[]>("/runs?limit=100");
  const list = rows<RunPM>(f.data, "runs");
  return (
    <State f={f} empty="No decisions yet. Decisions appear once runs complete." isEmpty={list.length === 0}>
      <p className="px-2 py-1 text-xs text-neutral-400">Outcome per run. PM decision shows when the API includes it on the run row; open the run for full intent and gate detail.</p>
      <table className={tableCls}>
        <caption className="sr-only">Decisions</caption>
        <thead><tr>{["Started", "Run", "Symbol", "Outcome", "PM decision", "PM reason"].map((h) => <th key={h} scope="col" className={th}>{h}</th>)}</tr></thead>
        <tbody>
          {list.map((r) => {
            const o = outcomeWord(r);
            return (
              <tr key={r.id}>
                <td className={td}>{ts(r.started_at)}</td>
                <td className={td}><Link href={`/runs/${r.id}`} className="underline text-sky-300">{r.id.slice(0, 8)}</Link></td>
                <td className={td}>{r.symbol}</td>
                <td className={td}><Badge text={o.text} tone={o.tone} /></td>
                <td className={td}>{r.pm_decision ? r.pm_decision.toUpperCase() : "see run"}</td>
                <td className={td}>{r.pm_reason ?? "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </State>
  );
}

interface OrderEvent { id?: number; from_state?: string | null; to_state?: string; payload?: unknown; created_at?: string }
type OrderEx = Order & { events?: OrderEvent[] };

export function OrdersTab() {
  const f = useApi<OrderEx[]>("/orders?limit=100&include=events");
  const list = rows<OrderEx>(f.data, "orders");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const toggle = (id: string) => setOpen((s) => { const x = new Set(s); if (x.has(id)) x.delete(id); else x.add(id); return x; });
  return (
    <State f={f} empty="No orders yet." isEmpty={list.length === 0}>
      <table className={tableCls}>
        <caption className="sr-only">Orders with state-machine event trail</caption>
        <thead><tr>{["", "Created", "Symbol", "Side", "Size", "State", "Client order id", "Venue order id", "Latency", "Net"].map((h, i) => <th key={i} scope="col" className={th}>{h || <span className="sr-only">Expand</span>}</th>)}</tr></thead>
        <tbody>
          {list.map((o) => {
            const isOpen = open.has(o.id);
            return (
              <Fragment key={o.id}>
                <tr>
                  <td className={td}><button className={btn} aria-expanded={isOpen} aria-controls={`ev-${o.id}`} onClick={() => toggle(o.id)}>{isOpen ? "Hide" : "Events"}{o.events ? ` (${o.events.length})` : ""}</button></td>
                  <td className={td}>{ts(o.created_at)}</td>
                  <td className={td}>{o.symbol}</td>
                  <td className={td}>{o.side.toUpperCase()}</td>
                  <td className={td}>{num(n(o.size))}</td>
                  <td className={td}><Badge text={o.state} tone={/reject|fail|cancel/i.test(o.state) ? "bad" : /fill/i.test(o.state) ? "ok" : "neutral"} /></td>
                  <td className={`${td} break-all`}>{o.client_order_id}</td>
                  <td className={`${td} break-all`}>{o.venue_order_id ?? "—"}</td>
                  <td className={td}>{o.latency_ms == null ? "—" : `${num(n(o.latency_ms), 0)} ms`}</td>
                  <td className={td}>{o.network}</td>
                </tr>
                {isOpen && (
                  <tr id={`ev-${o.id}`}>
                    <td className={td} colSpan={10}>
                      {!o.events || o.events.length === 0 ? <span className="text-neutral-400">No events recorded.</span> : (
                        <ol className="space-y-1">
                          {o.events.map((e, i) => (
                            <li key={e.id ?? i} className="flex flex-wrap gap-3">
                              <span className="text-neutral-400">{ts(e.created_at)}</span>
                              <span>{e.from_state ?? "(new)"} → <strong>{e.to_state}</strong></span>
                              {e.payload != null && <span className="break-all text-neutral-400">{JSON.stringify(e.payload)}</span>}
                            </li>
                          ))}
                        </ol>
                      )}
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </State>
  );
}

/** Previous UTC day 18:00 -> today 06:00 UTC. */
export function lastNightRange(now = new Date()): [Date, Date] {
  const end = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), 6));
  const start = new Date(end.getTime() - 12 * 3600_000);
  return [start, end];
}

export function FillsTab() {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [night, setNight] = useState(false);
  const f = useApi<Fill[]>("/fills?limit=500");
  const all = rows<Fill>(f.data, "fills");
  const [a, b] = lastNightRange();
  const list = useMemo(() => {
    let lo = from ? new Date(from + "T00:00:00Z").getTime() : -Infinity;
    let hi = to ? new Date(to + "T23:59:59Z").getTime() : Infinity;
    if (night) {
      const [s, e] = lastNightRange();
      lo = s.getTime();
      hi = e.getTime();
    }
    return all.filter((x) => { const t = new Date(x.ts).getTime(); return t >= lo && t <= hi; });
  }, [all, from, to, night]);
  return (
    <div>
      <div className="flex flex-wrap items-end gap-3 p-2">
        <label className="text-xs text-neutral-400">From (UTC date)<br /><input type="date" className={inputCls} value={from} onChange={(e) => { setFrom(e.target.value); setNight(false); }} /></label>
        <label className="text-xs text-neutral-400">To (UTC date)<br /><input type="date" className={inputCls} value={to} onChange={(e) => { setTo(e.target.value); setNight(false); }} /></label>
        <button className={btn} aria-pressed={night} onClick={() => setNight((v) => !v)}>Last night ({ts(a.toISOString()).slice(5, 16)} → {ts(b.toISOString()).slice(5, 16)} UTC){night ? " [on]" : ""}</button>
        {(from || to || night) && <button className={btn} onClick={() => { setFrom(""); setTo(""); setNight(false); }}>Clear filter</button>}
      </div>
      <State f={f} empty={all.length === 0 ? "No fills yet." : "No fills in this date range."} isEmpty={list.length === 0}>
        <table className={tableCls}>
          <caption className="sr-only">Fills</caption>
          <thead><tr>{["Time", "Symbol", "Side", "Price", "Size", "Fee", "Closed PnL", "Network", "Order"].map((h) => <th key={h} scope="col" className={th}>{h}</th>)}</tr></thead>
          <tbody>
            {list.map((x) => {
              const pnl = n(x.closed_pnl);
              return (
                <tr key={x.id}>
                  <td className={td}>{ts(x.ts)}</td><td className={td}>{x.symbol}</td><td className={td}>{x.side.toUpperCase()}</td>
                  <td className={td}>{usd(n(x.px))}</td><td className={td}>{num(n(x.size))}</td><td className={td}>{usd(n(x.fee_usd), 4)}</td>
                  <td className={td}>{pnl == null ? "—" : `${pnl > 0 ? "+" : ""}${usd(pnl)}`}</td>
                  <td className={td}>{x.network}</td><td className={td}>{x.order_id?.slice(0, 8) ?? "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </State>
    </div>
  );
}

interface AuditRow { id: number; ts: string; network: string; actor: string; action: string; run_id?: string | null; order_id?: string | null; payload?: unknown }

export function AuditTab() {
  const [action, setAction] = useState("");
  const [applied, setApplied] = useState("");
  const f = useApi<AuditRow[]>(`/audit?limit=200${applied ? `&action=${encodeURIComponent(applied)}` : ""}`);
  const list = rows<AuditRow>(f.data, "rows");
  const [open, setOpen] = useState<Set<number>>(new Set());
  const toggle = (id: number) => setOpen((s) => { const x = new Set(s); if (x.has(id)) x.delete(id); else x.add(id); return x; });
  return (
    <div>
      <form className="flex items-end gap-2 p-2" onSubmit={(e) => { e.preventDefault(); setApplied(action.trim()); }}>
        <label className="text-xs text-neutral-400">Filter by action<br /><input className={inputCls} value={action} onChange={(e) => setAction(e.target.value)} placeholder="e.g. admin.network" /></label>
        <button type="submit" className={btn}>Apply</button>
        {applied && <button type="button" className={btn} onClick={() => { setAction(""); setApplied(""); }}>Clear</button>}
      </form>
      <State f={f} empty={applied ? `No audit rows with action "${applied}".` : "No audit rows yet."} isEmpty={list.length === 0}>
        <table className={tableCls}>
          <caption className="sr-only">Audit trail</caption>
          <thead><tr>{["", "Time", "Actor", "Action", "Network", "Run", "Order"].map((h, i) => <th key={i} scope="col" className={th}>{h || <span className="sr-only">Payload</span>}</th>)}</tr></thead>
          <tbody>
            {list.map((r) => (
              <Fragment key={r.id}>
                <tr>
                  <td className={td}><button className={btn} aria-expanded={open.has(r.id)} onClick={() => toggle(r.id)}>{open.has(r.id) ? "Hide" : "Payload"}</button></td>
                  <td className={td}>{ts(r.ts)}</td><td className={td}>{r.actor}</td><td className={td}>{r.action}</td><td className={td}>{r.network}</td>
                  <td className={td}>{r.run_id ? <Link href={`/runs/${r.run_id}`} className="underline text-sky-300">{r.run_id.slice(0, 8)}</Link> : "—"}</td>
                  <td className={td}>{r.order_id?.slice(0, 8) ?? "—"}</td>
                </tr>
                {open.has(r.id) && <tr><td className={td} colSpan={7}><Json v={r.payload ?? null} /></td></tr>}
              </Fragment>
            ))}
          </tbody>
        </table>
      </State>
    </div>
  );
}

interface CostRow { run_id: string; model_profile: string; cost_usd: number; tokens_in: number; tokens_out: number; duration_s: number | null }

export function CostsTab() {
  const f = useApi<unknown>("/metrics/costs");
  const list = rows<CostRow>(f.data, "runs", "rows", "items");
  const byProfile = useMemo(() => {
    const m = new Map<string, { runs: number; cost: number; tin: number; tout: number }>();
    for (const r of list) {
      const e = m.get(r.model_profile) ?? { runs: 0, cost: 0, tin: 0, tout: 0 };
      e.runs++;
      e.cost += Number(r.cost_usd) || 0;
      e.tin += Number(r.tokens_in) || 0;
      e.tout += Number(r.tokens_out) || 0;
      m.set(r.model_profile, e);
    }
    return [...m.entries()];
  }, [list]);
  const total = byProfile.reduce((s, [, e]) => s + e.cost, 0);
  return (
    <State f={f} empty="No cost data yet." isEmpty={list.length === 0}>
      <h2 className="px-2 pt-2 text-sm font-semibold">Totals by model profile</h2>
      <table className={tableCls}>
        <thead><tr>{["Profile", "Runs", "Cost", "Tokens in", "Tokens out"].map((h) => <th key={h} scope="col" className={th}>{h}</th>)}</tr></thead>
        <tbody>
          {byProfile.map(([p, e]) => <tr key={p}><td className={td}>{p}</td><td className={td}>{e.runs}</td><td className={td}>{usd(e.cost, 4)}</td><td className={td}>{num(e.tin, 0)}</td><td className={td}>{num(e.tout, 0)}</td></tr>)}
          <tr><td className={`${td} font-bold`}>TOTAL</td><td className={td}>{list.length}</td><td className={`${td} font-bold`}>{usd(total, 4)}</td><td className={td} colSpan={2} /></tr>
        </tbody>
      </table>
      <h2 className="px-2 pt-4 text-sm font-semibold">Cost per run</h2>
      <table className={tableCls}>
        <thead><tr>{["Run", "Profile", "Cost", "Tokens in", "Tokens out", "Duration"].map((h) => <th key={h} scope="col" className={th}>{h}</th>)}</tr></thead>
        <tbody>
          {list.map((r) => (
            <tr key={r.run_id}>
              <td className={td}><Link href={`/runs/${r.run_id}`} className="underline text-sky-300">{r.run_id.slice(0, 8)}</Link></td>
              <td className={td}>{r.model_profile}</td><td className={td}>{usd(n(r.cost_usd), 4)}</td>
              <td className={td}>{num(n(r.tokens_in), 0)}</td><td className={td}>{num(n(r.tokens_out), 0)}</td>
              <td className={td}>{r.duration_s == null ? "—" : `${Number(r.duration_s).toFixed(1)} s`}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </State>
  );
}

interface Latency { p50_ms: number | null; p95_ms: number | null; count: number; histogram: { bucket_ms: number; count: number }[] }

export function LatencyTab() {
  const f = useApi<Latency>("/metrics/latency");
  const d = f.data;
  const hist = d?.histogram ?? [];
  const max = Math.max(1, ...hist.map((h) => Number(h.count)));
  return (
    <State f={f} empty="No order latency samples yet." isEmpty={!d || !d.count}>
      {d && (
        <div className="p-3">
          <div className="flex gap-10">
            {([["p50", d.p50_ms], ["p95", d.p95_ms]] as const).map(([k, v]) => (
              <div key={k}><div className="text-xs uppercase text-neutral-400">{k} latency</div><div className="font-mono text-4xl tabular-nums">{v == null ? "—" : `${num(Number(v), 0)} ms`}</div></div>
            ))}
            <div><div className="text-xs uppercase text-neutral-400">Samples</div><div className="font-mono text-4xl tabular-nums">{num(d.count, 0)}</div></div>
          </div>
          <h2 className="mb-2 mt-5 text-sm font-semibold">Histogram (order submit to venue ack; bucket in ms)</h2>
          <ul className="space-y-1" aria-label="Latency histogram">
            {hist.map((h) => (
              <li key={h.bucket_ms} className="flex items-center gap-2 font-mono text-sm tabular-nums">
                <span className="w-24 text-right text-neutral-400">≥ {num(Number(h.bucket_ms), 0)} ms</span>
                <div className="h-4 flex-1 bg-neutral-900"><div className="h-4 bg-sky-600" style={{ width: `${(Number(h.count) / max) * 100}%` }} /></div>
                <span className="w-16">{num(Number(h.count), 0)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </State>
  );
}

"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { num, pct, signedUsd, ts, usd } from "@/lib/format";
import type { Fill, Order, Position } from "@/lib/types";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/ErrorState";
import { PnL } from "@/components/ui/PnL";
import { SideLabel } from "@/components/ui/SideLabel";
import { Skeleton } from "@/components/ui/Spinner";
import { StaleBadge } from "@/components/ui/StaleBadge";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/Table";
import { useShell } from "@/components/shell/ShellContext";
import { ReduceDialog } from "./ReduceDialog";

interface DeskData {
  network: string; equity_usd: number; margin_used: number; positions: Position[]; open_orders: Order[]; stale: boolean; as_of: string;
}

const utcDay = (s: string) => new Date(s).toISOString().slice(0, 10);
const utcTime = (s: string) => new Date(s).toISOString().slice(11, 19);

function Stat({ label, value, sub }: { label: string; value: React.ReactNode; sub?: React.ReactNode }) {
  return (
    <div className="rounded border border-zinc-800 bg-zinc-900/60 px-4 py-2">
      <div className="text-[11px] uppercase tracking-wider text-zinc-500">{label}</div>
      <div className="num text-xl font-semibold">{value}</div>
      {sub && <div className="num text-xs text-zinc-400">{sub}</div>}
    </div>
  );
}

export function DeskView() {
  const { subscribe, stream } = useShell();
  const [desk, setDesk] = useState<DeskData | null>(null);
  const [deskErr, setDeskErr] = useState<unknown>(null);
  const [fills, setFills] = useState<Fill[] | null>(null);
  const [fillsErr, setFillsErr] = useState<unknown>(null);
  const [reducing, setReducing] = useState<Position | null>(null);

  const loadDesk = useCallback(() => api<DeskData>("/desk").then((d) => { setDesk(d); setDeskErr(null); }, setDeskErr), []);
  const loadFills = useCallback(() => api<Fill[]>("/fills?limit=50").then((f) => { setFills(f); setFillsErr(null); }, setFillsErr), []);
  const refresh = useCallback(() => { loadDesk(); loadFills(); }, [loadDesk, loadFills]);

  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 10000);
    return () => clearInterval(t);
  }, [refresh]);
  useEffect(() => subscribe((e) => { if (e.type === "order.update" || e.type === "fill") refresh(); }), [subscribe, refresh]);

  const fillGroups = useMemo(() => {
    const g = new Map<string, Fill[]>();
    for (const f of [...(fills ?? [])].sort((a, b) => +new Date(b.ts) - +new Date(a.ts))) {
      const d = utcDay(f.ts);
      g.set(d, [...(g.get(d) ?? []), f]);
    }
    return [...g.entries()];
  }, [fills]);
  const today = new Date().toISOString().slice(0, 10);
  const yesterday = new Date(Date.now() - 86400000).toISOString().slice(0, 10);

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-3">
        <h1 className="text-base font-semibold">Desk</h1>
        {desk?.stale && <StaleBadge label="STALE — desk data is out of date" />}
        {stream === "disconnected" && <Badge tone="red">LIVE UPDATES DISCONNECTED — refreshing every 10s</Badge>}
        {desk && <span className="num ml-auto text-xs text-zinc-500">as of {ts(desk.as_of)}</span>}
      </div>
      {desk?.stale && (
        <div role="alert" className="rounded border border-amber-500 bg-amber-950/50 px-3 py-2 text-sm text-amber-200">
          STALE: account and market data is behind the exchange feed. Do not rely on these figures.
        </div>
      )}
      {deskErr != null && <ErrorState error={deskErr} onRetry={loadDesk} title="Could not load desk" />}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {desk ? (
          <>
            <Stat label="Equity" value={usd(desk.equity_usd)} />
            <Stat label="Margin used" value={usd(desk.margin_used)} sub={desk.equity_usd ? `${pct(desk.margin_used / desk.equity_usd, 1)} of equity` : undefined} />
            <Stat label="Unrealised PnL" value={<PnL value={desk.positions.reduce((s, p) => s + p.unrealized_pnl, 0)} />} />
            <Stat label="Network" value={<span className="uppercase">{desk.network}</span>} />
          </>
        ) : deskErr == null ? Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-16" />) : null}
      </div>

      <Card title="Positions" bodyClassName="p-0">
        {!desk ? <div className="p-3"><Skeleton rows={3} /></div> : desk.positions.length === 0 ? <EmptyState>No open positions</EmptyState> : (
          <Table caption="Open positions">
            <THead><tr>
              <TH>Symbol</TH><TH>Side</TH><TH right>Size</TH><TH right>Entry</TH><TH right>Mark</TH><TH right>Liq. price</TH>
              <TH right>Unrealised PnL</TH><TH right>Funding paid</TH><TH right>Lev.</TH><TH><span className="sr-only">Actions</span></TH>
            </tr></THead>
            <TBody>
              {desk.positions.map((p) => (
                <TR key={p.symbol}>
                  <TD className="font-semibold">{p.symbol}</TD>
                  <TD><SideLabel side={p.side} /></TD>
                  <TD num>{num(p.size)}</TD>
                  <TD num>{usd(p.entry_px)}</TD>
                  <TD num>{usd(p.mark_px)}{desk.stale && <span className="ml-1 text-[10px] text-amber-300">STALE</span>}</TD>
                  <TD num>{usd(p.liquidation_px)}</TD>
                  <TD right><PnL value={p.unrealized_pnl} /></TD>
                  <TD num>{signedUsd(p.funding_paid)}</TD>
                  <TD num>{p.leverage}x</TD>
                  <TD right><Button size="sm" onClick={() => setReducing(p)} aria-label={`Reduce ${p.symbol} position`}>Reduce…</Button></TD>
                </TR>
              ))}
            </TBody>
          </Table>
        )}
      </Card>

      <Card title="Open orders" bodyClassName="p-0">
        {!desk ? <div className="p-3"><Skeleton rows={2} /></div> : desk.open_orders.length === 0 ? <EmptyState>No open orders</EmptyState> : (
          <Table caption="Open orders">
            <THead><tr><TH>Kind</TH><TH>Symbol</TH><TH>Side</TH><TH right>Size</TH><TH right>Price / trigger</TH><TH>Reduce-only</TH><TH>State</TH></tr></THead>
            <TBody>
              {desk.open_orders.map((o) => (
                <TR key={o.id}>
                  <TD>{o.kind}</TD><TD className="font-semibold">{o.symbol}</TD><TD><SideLabel side={o.side} /></TD>
                  <TD num>{num(o.size)}</TD>
                  <TD num>{o.trigger_px != null ? `trigger ${usd(o.trigger_px)}` : o.limit_px != null ? usd(o.limit_px) : "market"}</TD>
                  <TD>{o.reduce_only ? "YES" : "no"}</TD>
                  <TD><Badge>{o.state}</Badge></TD>
                </TR>
              ))}
            </TBody>
          </Table>
        )}
      </Card>

      <Card title="Recent fills (latest 50, UTC)" id="fills" bodyClassName="p-0"
        actions={<span className="text-[11px] text-zinc-500">grouped by UTC date</span>}>
        {fillsErr != null ? <div className="p-3"><ErrorState error={fillsErr} onRetry={loadFills} title="Could not load fills" /></div>
          : !fills ? <div className="p-3"><Skeleton rows={4} /></div>
          : fills.length === 0 ? <EmptyState>No fills yet</EmptyState>
          : (
            <Table caption="Recent fills">
              <THead><tr><TH>Time (UTC)</TH><TH>Symbol</TH><TH>Side</TH><TH right>Size</TH><TH right>Price</TH><TH right>Fee</TH><TH right>Closed PnL</TH></tr></THead>
              {fillGroups.map(([day, rows]) => (
                <TBody key={day}>
                  <tr className="bg-zinc-800/60">
                    <th colSpan={7} scope="colgroup" className="px-2 py-1 text-left text-xs font-semibold text-zinc-200">
                      {day} UTC{day === today ? " — today" : day === yesterday ? " — yesterday / last night" : ""}
                      <span className="num ml-2 font-normal text-zinc-400">{rows.length} fill{rows.length === 1 ? "" : "s"}</span>
                    </th>
                  </tr>
                  {rows.map((f) => (
                    <TR key={f.id}>
                      <TD num className="!text-left">{utcTime(f.ts)}Z</TD>
                      <TD className="font-semibold">{f.symbol}</TD><TD><SideLabel side={f.side} /></TD>
                      <TD num>{num(f.size)}</TD><TD num>{usd(f.px)}</TD><TD num>{usd(f.fee_usd, 4)}</TD>
                      <TD right>{f.closed_pnl == null ? "—" : <PnL value={f.closed_pnl} />}</TD>
                    </TR>
                  ))}
                </TBody>
              ))}
            </Table>
          )}
      </Card>

      <ReduceDialog position={reducing} onClose={() => setReducing(null)} onDone={refresh} />
    </div>
  );
}

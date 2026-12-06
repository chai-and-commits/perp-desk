"use client";
import { num, ts, usd } from "@/lib/format";
import { Badge, State, rows, tableCls, td, th, useApi } from "@/components/history/common";

const STALE_AFTER_S = 120;

interface Feed { feed: string; symbol?: string; status?: string; last_msg_at?: string | null; age_s?: number | null }
interface Gap { dataset: string; symbol: string; gap_start: string; gap_end: string | null }
interface Health { feeds: Feed[]; gaps: Gap[] }

const age = (s: number | null | undefined) =>
  s == null ? "—" : s < 120 ? `${Math.round(s)} s` : s < 7200 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;

function FeedBadge({ status }: { status?: string }) {
  const s = (status ?? "unknown").toLowerCase();
  if (s === "ok") return <Badge text="OK" tone="ok" />;
  if (s === "stale") return <Badge text="STALE" tone="warn" />;
  if (s === "disconnected") return <Badge text="DISCONNECTED" tone="bad" />;
  return <Badge text="UNKNOWN" />;
}

function Health() {
  const f = useApi<Health>("/data/health");
  const feeds = rows<Feed>(f.data?.feeds);
  const gaps = rows<Gap>(f.data?.gaps);
  return (
    <>
      <section aria-label="Feed health">
        <h2 className="mb-1 text-sm font-semibold">Feed health</h2>
        <State f={f} empty="No feeds reported." isEmpty={feeds.length === 0}>
          <table className={tableCls}>
            <caption className="sr-only">Feed health</caption>
            <thead><tr>{["Feed", "Symbol", "Status", "Last message", "Age"].map((h) => <th key={h} scope="col" className={th}>{h}</th>)}</tr></thead>
            <tbody>
              {feeds.map((x, i) => (
                <tr key={`${x.feed}-${x.symbol}-${i}`}>
                  <td className={td}>{x.feed}</td><td className={td}>{x.symbol ?? "—"}</td>
                  <td className={td}><FeedBadge status={x.status} /></td>
                  <td className={td}>{ts(x.last_msg_at)}</td><td className={td}>{age(x.age_s)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </State>
      </section>
      <section aria-label="Open data gaps">
        <h2 className="mb-1 mt-5 text-sm font-semibold">Open data gaps</h2>
        <State f={f} empty="No open data gaps." isEmpty={gaps.length === 0}>
          <table className={tableCls}>
            <caption className="sr-only">Open data gaps</caption>
            <thead><tr>{["Dataset", "Symbol", "Start", "End"].map((h) => <th key={h} scope="col" className={th}>{h}</th>)}</tr></thead>
            <tbody>
              {gaps.map((g, i) => (
                <tr key={i}><td className={td}>{g.dataset}</td><td className={td}>{g.symbol}</td><td className={td}>{ts(g.gap_start)}</td><td className={td}>{g.gap_end ? ts(g.gap_end) : "OPEN"}</td></tr>
              ))}
            </tbody>
          </table>
        </State>
      </section>
    </>
  );
}

type Snap = Record<string, unknown>;
const pick = (o: Snap | undefined | null, ...k: string[]) => {
  for (const key of k) if (o && o[key] != null) return o[key];
  return null;
};
const nn = (v: unknown) => (v == null ? null : Number(v));

function MarketRow({ symbol }: { symbol: string }) {
  const f = useApi<{ snapshot?: Snap; funding?: Snap[] }>(`/market/${symbol}`);
  const snap = f.data?.snapshot;
  const tsv = pick(snap, "ts", "as_of") as string | null;
  const ageS = nn(pick(snap, "age_s")) ?? (tsv ? (Date.now() - new Date(tsv).getTime()) / 1000 : null);
  const stale = ageS != null && ageS > STALE_AFTER_S;
  const fundingList = f.data?.funding ?? [];
  const lastF = fundingList.length ? fundingList[fundingList.length - 1] : undefined;
  const funding = nn(pick(snap, "funding_rate", "funding")) ?? nn(pick(lastF, "rate", "funding_rate"));
  return (
    <tr>
      <td className={td}>{symbol}</td>
      {f.loading && !f.data ? <td className={td} colSpan={5}>Loading…</td> : f.error ? <td className={td} colSpan={5} role="alert">ERROR: {f.error}</td> : !snap ? <td className={td} colSpan={5}>No snapshot stored.</td> : (
        <>
          <td className={td}>{usd(nn(pick(snap, "mark_px", "mark")))}</td>
          <td className={td}>{funding == null ? "—" : `${(funding * 100).toFixed(4)}%`}</td>
          <td className={td}>{num(nn(pick(snap, "open_interest", "oi")), 2)}</td>
          <td className={td}>{ts(tsv)} ({age(ageS)} ago)</td>
          <td className={td}>{stale ? <Badge text="STALE" tone="warn" /> : <Badge text="FRESH" tone="ok" />}</td>
        </>
      )}
    </tr>
  );
}

function Market() {
  const st = useApi<{ symbols?: string[] }>("/status");
  const symbols = st.data?.symbols?.length ? st.data.symbols : ["BTC", "ETH", "SOL"];
  return (
    <section aria-label="Market snapshot">
      <h2 className="mb-1 mt-5 text-sm font-semibold">Market snapshot (stale after {STALE_AFTER_S} s)</h2>
      <table className={tableCls}>
        <caption className="sr-only">Market snapshot per symbol</caption>
        <thead><tr>{["Symbol", "Mark", "Funding (current)", "Open interest", "Snapshot time", "Freshness"].map((h) => <th key={h} scope="col" className={th}>{h}</th>)}</tr></thead>
        <tbody>{symbols.map((s) => <MarketRow key={s} symbol={s} />)}</tbody>
      </table>
    </section>
  );
}

export default function DataPage() {
  return (
    <main className="mx-auto max-w-[1280px] p-3 text-neutral-200">
      <h1 className="mb-2 text-lg font-semibold">Data</h1>
      <Health />
      <Market />
    </main>
  );
}

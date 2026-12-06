"use client";
import { Badge } from "@/components/ui/Badge";
import { useShell } from "./ShellContext";
import { KillSwitchButton } from "./KillSwitch";

function Item({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className="text-zinc-500">{label}</span>
      <span className="font-semibold text-zinc-100">{children}</span>
    </span>
  );
}

export function StatusBar() {
  const { status, statusError, stream } = useShell();
  const feeds = status?.feeds ?? [];
  const bad = feeds.filter((f) => f.status !== "ok");
  const stale = bad.length > 0;
  const netTone = status?.network === "mainnet" ? "red" : status?.network === "testnet" ? "amber" : "grey";
  return (
    <div className="flex flex-wrap items-center gap-x-5 gap-y-1 border-b border-zinc-800 bg-zinc-950 px-3 py-1 text-xs" aria-label="System status">
      {!status ? (
        <span className="text-zinc-400">{statusError ? "STATUS UNAVAILABLE — cannot reach API" : "Loading status…"}</span>
      ) : (
        <>
          <Item label="Network"><Badge tone={netTone}>{status.network}</Badge></Item>
          <Item label="Model">{status.model_profile}</Item>
          <Item label="Mode"><Badge tone={status.mode === "auto" ? "blue" : "neutral"}>{status.mode}</Badge></Item>
          <Item label="Feeds">
            <span className="inline-flex items-center gap-1" title={feeds.map((f) => `${f.feed}/${f.symbol}: ${f.status}`).join("\n")}>
              <span aria-hidden className={`inline-block h-2 w-2 rounded-full ${stale ? "bg-amber-400" : "bg-emerald-400"}`} />
              {feeds.length === 0 ? "no feeds" : stale ? `stale (${bad.length}/${feeds.length})` : "ok"}
            </span>
          </Item>
          {status.open_gaps > 0 && <Item label="Gaps">{status.open_gaps}</Item>}
          {statusError ? <Badge tone="amber">STATUS STALE</Badge> : null}
        </>
      )}
      <Item label="Stream">
        <span className="inline-flex items-center gap-1">
          <span aria-hidden className={`inline-block h-2 w-2 rounded-full ${stream === "open" ? "bg-emerald-400" : stream === "connecting" ? "bg-zinc-400" : "bg-red-500"}`} />
          {stream === "open" ? "connected" : stream === "connecting" ? "connecting" : "disconnected"}
        </span>
      </Item>
      <span className="ml-auto"><KillSwitchButton /></span>
    </div>
  );
}

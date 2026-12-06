"use client";
import { Badge } from "@/components/ui/Badge";
import { useShell } from "./ShellContext";

/** Full-width banner so the active network can never be mistaken. */
export function NetworkBanner() {
  const { status } = useShell();
  if (!status) return null;
  const n = status.network;
  if (n === "mainnet")
    return (
      <div role="status" className="flex items-center justify-center gap-3 border-y-4 border-red-500 bg-red-700 py-1.5 text-sm font-black uppercase tracking-widest text-white">
        <span>MAINNET — REAL FUNDS</span>
        {status.mainnet_locked && <Badge tone="grey" className="border-white bg-black text-white">LOCKED</Badge>}
      </div>
    );
  if (n === "testnet")
    return <div role="status" className="bg-amber-500 py-0.5 text-center text-xs font-bold uppercase tracking-widest text-black">TESTNET</div>;
  return <div role="status" className="bg-zinc-700 py-0.5 text-center text-xs font-bold uppercase tracking-widest text-zinc-100">PAPER</div>;
}

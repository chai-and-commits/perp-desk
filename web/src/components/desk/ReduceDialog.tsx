"use client";
import { useState } from "react";
import { post } from "@/lib/api";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { SideLabel } from "@/components/ui/SideLabel";
import { num, usd } from "@/lib/format";
import type { GateResult, Position } from "@/lib/types";

export function ReduceDialog({ position, onClose, onDone }: { position: Position | null; onClose: () => void; onDone: () => void }) {
  const [fraction, setFraction] = useState(0.5);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<{ order_id?: string; gate?: GateResult } | null>(null);

  const close = () => { setErr(null); setResult(null); setBusy(false); onClose(); if (result) onDone(); };
  const submit = async () => {
    if (!position) return;
    setBusy(true); setErr(null);
    try {
      setResult(await post(`/positions/${position.symbol}/reduce`, { fraction }));
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };
  return (
    <Dialog open={!!position} title={position ? `Reduce ${position.symbol} position` : "Reduce"} onClose={close}>
      {position && (
        <>
          <p className="mb-3 text-sm text-zinc-300">
            <SideLabel side={position.side} /> <span className="num">{num(position.size)}</span> {position.symbol} (notional <span className="num">{usd(position.notional_usd)}</span>).
            Sends a reduce-only order through the risk gate.
          </p>
          {!result && (
            <fieldset className="mb-3">
              <legend className="mb-1 text-xs text-zinc-400">Fraction to close</legend>
              <div className="flex gap-2">
                {[0.25, 0.5, 1].map((f) => (
                  <label key={f} className={`flex-1 cursor-pointer rounded border px-2 py-1 text-center text-sm focus-within:outline focus-within:outline-2 focus-within:outline-sky-400 ${fraction === f ? "border-sky-500 bg-sky-950" : "border-zinc-600"}`}>
                    <input type="radio" name="fraction" className="sr-only" checked={fraction === f} onChange={() => setFraction(f)} />
                    {f * 100}%
                  </label>
                ))}
              </div>
              <p className="num mt-2 text-xs text-zinc-400">≈ {num(position.size * fraction)} {position.symbol} ({usd(position.notional_usd * fraction)})</p>
            </fieldset>
          )}
          {err && <p role="alert" className="mb-2 text-sm text-red-300">ERROR: {err}</p>}
          {result && (
            <div role="status" className="mb-3 text-sm">
              {result.gate && !result.gate.passed
                ? <p className="text-red-300">REJECTED by risk gate: {result.gate.reason ?? result.gate.checks.filter((c) => !c.passed).map((c) => c.detail).join("; ")}</p>
                : <p className="text-emerald-300">Submitted. Order <span className="num">{result.order_id}</span></p>}
            </div>
          )}
          <div className="flex justify-end gap-2">
            <Button onClick={close} data-autofocus>{result ? "Close" : "Cancel"}</Button>
            {!result && <Button variant="danger" onClick={submit} disabled={busy}>{busy ? "Submitting…" : `Reduce ${fraction * 100}%`}</Button>}
          </div>
        </>
      )}
    </Dialog>
  );
}

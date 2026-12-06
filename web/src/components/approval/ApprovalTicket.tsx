"use client";
import Link from "next/link";
import { useId, useState } from "react";
import { post } from "@/lib/api";
import { num, ts, usd } from "@/lib/format";
import type { GateCheck, Intent } from "@/lib/types";
import { IntentFields, PmDecision } from "@/components/run/IntentCard";
import { EvidenceList, GateChecks, NetworkBadge, SideWord, tnum } from "@/components/run/primitives";

export interface Ticket {
  intent: Intent;
  evidence: unknown[] | null;
  gate: { passed: boolean; checks: GateCheck[] } | null;
  run_id: string | null;
}

export type TicketResult =
  | { kind: "approved"; order_id: string | null; gate: { passed: boolean; checks: GateCheck[]; reason?: string } | null; notional: number }
  | { kind: "rejected"; reason: string };

export default function ApprovalTicket({ t, result, onResolved }: { t: Ticket; result?: TicketResult; onResolved: (id: string, r: TicketResult) => void }) {
  const { intent } = t;
  const uid = useId();
  const startNotional = Number(intent.pm_notional ?? intent.notional_usd);
  const [notional, setNotional] = useState(String(startNotional));
  const [mode, setMode] = useState<"idle" | "confirm" | "reject">("idle");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const n = Number(notional);
  const valid = notional.trim() !== "" && isFinite(n) && n > 0;
  const price = intent.limit_px != null ? Number(intent.limit_px) : null;
  const lev = Number(intent.leverage) || 1;
  const mainnet = intent.network === "mainnet";

  async function approve() {
    setBusy(true);
    setErr(null);
    try {
      const r = await post<{ order_id: string | null; gate: { passed: boolean; checks: GateCheck[]; reason?: string } | null }>(`/approvals/${intent.id}/approve`, { notional_usd: n });
      onResolved(intent.id, { kind: "approved", order_id: r.order_id ?? null, gate: r.gate ?? null, notional: n });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      setMode("idle");
    } finally {
      setBusy(false);
    }
  }

  async function reject() {
    setBusy(true);
    setErr(null);
    try {
      await post(`/approvals/${intent.id}/reject`, { reason: reason.trim() });
      onResolved(intent.id, { kind: "rejected", reason: reason.trim() });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <article aria-labelledby={`${uid}-h`} className={`rounded border bg-zinc-950 ${mainnet ? "border-red-700" : "border-zinc-800"}`}>
      <header className="flex flex-wrap items-center gap-3 border-b border-zinc-800 px-3 py-2">
        <NetworkBadge network={intent.network} />
        <h2 id={`${uid}-h`} className={`text-sm font-semibold ${tnum}`}>
          <SideWord side={intent.side} /> {intent.symbol} {usd(Number(intent.notional_usd))} · {intent.order_type.toUpperCase()}
          {price != null && ` @ ${num(price, 6)}`} · {num(lev, 2)}x
        </h2>
        <span className="ml-auto text-[11px] text-zinc-500">
          {ts(intent.created_at)}
          {t.run_id && (
            <>
              {" · "}
              <Link href={`/runs/${t.run_id}`} className="text-sky-400 hover:underline">from run {t.run_id.slice(0, 8)}</Link>
            </>
          )}
        </span>
      </header>
      {mainnet && <p className="border-b border-red-900 bg-red-950/40 px-3 py-1 text-xs font-bold text-red-400">MAINNET — approving sends a REAL order with real funds.</p>}

      <div className="grid grid-cols-1 gap-3 p-3 lg:grid-cols-3">
        <div>
          <h3 className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-zinc-400">Intent</h3>
          <IntentFields intent={intent} />
          <div className="mt-2">
            <PmDecision intent={intent} />
          </div>
        </div>
        <div>
          <h3 className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-zinc-400">Evidence behind it</h3>
          <EvidenceList evidence={t.evidence ?? (intent.evidence as unknown[] | null)} />
        </div>
        <div>
          <h3 className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-zinc-400">Risk gate (at proposal)</h3>
          {t.gate ? <GateChecks checks={t.gate.checks} passed={t.gate.passed} /> : <p className="text-xs text-zinc-500">No gate result.</p>}
        </div>
      </div>

      <footer className="border-t border-zinc-800 p-3">
        {result ? (
          <ResultView result={result} />
        ) : (
          <div className="space-y-2">
            <div className="flex flex-wrap items-end gap-3">
              <label className="flex flex-col gap-1 text-xs text-zinc-400" htmlFor={`${uid}-n`}>
                Size (notional USD)
                <input
                  id={`${uid}-n`}
                  type="number"
                  inputMode="decimal"
                  min={0}
                  step="any"
                  value={notional}
                  disabled={busy || mode === "confirm"}
                  onChange={(e) => setNotional(e.target.value)}
                  aria-invalid={!valid}
                  aria-describedby={`${uid}-size`}
                  className={`w-40 rounded border bg-zinc-900 px-2 py-1 text-sm text-zinc-100 ${tnum} ${valid ? "border-zinc-700" : "border-rose-600"}`}
                />
              </label>
              <p id={`${uid}-size`} className={`text-xs ${tnum} ${valid ? "text-zinc-300" : "text-rose-300"}`}>
                {valid ? (
                  <>
                    Resulting size: <b>{usd(n)}</b>
                    {price ? <> ≈ <b>{num(n / price, 6)} {intent.symbol}</b> at {num(price, 6)}</> : " (market order — coin size set at fill price)"}
                    {" · "}margin ≈ {usd(n / lev)} at {num(lev, 2)}x
                    {n !== startNotional && <span className="text-amber-300"> · edited from {usd(startNotional)} — gate re-checks this size</span>}
                  </>
                ) : (
                  "Enter a size greater than 0."
                )}
              </p>
            </div>

            {mode === "idle" && (
              <div className="flex gap-2">
                <button type="button" disabled={!valid || busy} onClick={() => setMode("confirm")} className="rounded bg-emerald-700 px-3 py-1.5 text-sm font-semibold text-white hover:bg-emerald-600 disabled:opacity-40">
                  ✓ Approve…
                </button>
                <button type="button" disabled={busy} onClick={() => setMode("reject")} className="rounded border border-rose-700 px-3 py-1.5 text-sm font-semibold text-rose-300 hover:bg-rose-950">
                  ✗ Reject…
                </button>
              </div>
            )}

            {mode === "confirm" && (
              <div role="alertdialog" aria-labelledby={`${uid}-c`} className={`rounded border p-2 ${mainnet ? "border-red-600 bg-red-950/30" : "border-emerald-800 bg-emerald-950/20"}`}>
                <p id={`${uid}-c`} className={`mb-2 text-sm ${tnum}`}>
                  Confirm: send <SideWord side={intent.side} /> {intent.symbol} <b>{usd(n)}</b> to <b className={mainnet ? "text-red-400" : ""}>{intent.network.toUpperCase()}</b>? The risk gate re-checks
                  this size first and may still block it.
                </p>
                <div className="flex gap-2">
                  <button type="button" autoFocus disabled={busy} onClick={approve} className="rounded bg-emerald-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-emerald-500 disabled:opacity-40">
                    {busy ? "Submitting…" : `Yes, approve ${usd(n)}`}
                  </button>
                  <button type="button" disabled={busy} onClick={() => setMode("idle")} className="rounded border border-zinc-600 px-3 py-1.5 text-sm text-zinc-300 hover:bg-zinc-800">
                    Cancel
                  </button>
                </div>
              </div>
            )}

            {mode === "reject" && (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (reason.trim()) reject();
                }}
                className="flex flex-wrap items-end gap-2"
              >
                <label className="flex flex-1 flex-col gap-1 text-xs text-zinc-400" htmlFor={`${uid}-r`}>
                  Reason for rejecting (required, recorded in the audit log)
                  <input id={`${uid}-r`} autoFocus value={reason} onChange={(e) => setReason(e.target.value)} className="rounded border border-zinc-700 bg-zinc-900 px-2 py-1 text-sm text-zinc-100" />
                </label>
                <button type="submit" disabled={!reason.trim() || busy} className="rounded bg-rose-700 px-3 py-1.5 text-sm font-semibold text-white hover:bg-rose-600 disabled:opacity-40">
                  {busy ? "Rejecting…" : "Reject order"}
                </button>
                <button type="button" onClick={() => setMode("idle")} className="rounded border border-zinc-600 px-3 py-1.5 text-sm text-zinc-300 hover:bg-zinc-800">
                  Cancel
                </button>
              </form>
            )}
            {err && <p role="alert" className="text-xs text-rose-300">Failed: {err}</p>}
          </div>
        )}
      </footer>
    </article>
  );
}

function ResultView({ result }: { result: TicketResult }) {
  if (result.kind === "rejected") {
    return (
      <p role="status" className="text-sm">
        <b className="text-rose-300">✗ REJECTED by you.</b> <span className="text-zinc-300">Reason: {result.reason}</span>
      </p>
    );
  }
  const passed = result.gate?.passed ?? !!result.order_id;
  return (
    <div role="status" className="space-y-2">
      {passed && result.order_id ? (
        <p className="text-sm">
          <b className="text-emerald-300">✓ APPROVED and submitted</b> at {usd(result.notional)}. Order id:{" "}
          <Link href={`/orders/${result.order_id}`} className="font-mono text-sky-400 hover:underline">{result.order_id}</Link>
        </p>
      ) : (
        <p className="text-sm">
          <b className="text-rose-300">✗ BLOCKED by the risk gate on re-check</b> at {usd(result.notional)} — no order was sent.
          {result.gate?.reason && <span className="text-zinc-300"> {result.gate.reason}</span>}
        </p>
      )}
      {result.gate && (
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-wider text-zinc-400">Gate re-check</p>
          <GateChecks checks={result.gate.checks} passed={result.gate.passed} />
        </div>
      )}
    </div>
  );
}

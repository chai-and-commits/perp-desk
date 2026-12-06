"use client";
import { useShell } from "@/components/shell/ShellContext";
import { useState, type ReactNode } from "react";
import { post } from "@/lib/api";
import type { DeskStatus, Network } from "@/lib/types";
import { Badge, State, btn, inputCls, tableCls, td, th, useApi } from "@/components/history/common";

type Result = { ok: boolean; msg: string } | null;

function ResultLine({ r }: { r: Result }) {
  if (!r) return null;
  return (
    <p role={r.ok ? "status" : "alert"} className={`mt-2 border px-2 py-1 text-sm ${r.ok ? "border-emerald-600 text-emerald-300" : "border-red-600 text-red-300"}`}>
      {r.ok ? "SUCCESS: " : "ERROR: "}
      {r.msg}
    </p>
  );
}

function Panel({ title, children, danger }: { title: string; children: ReactNode; danger?: boolean }) {
  return (
    <section className={`border p-3 ${danger ? "border-red-600 bg-red-950/30" : "border-neutral-700 bg-neutral-900/40"}`} aria-label={title}>
      <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide">{title}</h2>
      {children}
    </section>
  );
}

async function run(fn: () => Promise<unknown>, ok: string, set: (r: Result) => void, after: () => void) {
  try {
    await fn();
    set({ ok: true, msg: ok });
    after();
  } catch (e) {
    set({ ok: false, msg: e instanceof Error ? e.message : String(e) });
  }
}

export function AdminScreen() {
  const api = useApi<DeskStatus>("/status");
  const shell = useShell();
  // refresh this panel AND the header status bar after any admin change
  const st = { ...api, reload: () => { api.reload(); shell.refreshStatus(); } };
  const lim = useApi<unknown>("/limits");
  const s = st.data;
  return (
    <div className="space-y-3">
      <Panel title="Current state">
        <State f={st} empty="No status." isEmpty={!s}>
          {s && (
            <dl className="grid grid-cols-2 gap-x-6 gap-y-1 font-mono text-sm md:grid-cols-4">
              <div><dt className="text-xs uppercase text-neutral-400">Network</dt><dd>{s.network.toUpperCase()}</dd></div>
              <div><dt className="text-xs uppercase text-neutral-400">Model profile</dt><dd>{s.model_profile}</dd></div>
              <div><dt className="text-xs uppercase text-neutral-400">Mode</dt><dd>{s.mode.toUpperCase()}</dd></div>
              <div><dt className="text-xs uppercase text-neutral-400">Mainnet lock</dt><dd>{s.mainnet_locked ? "LOCKED" : "UNLOCKED"}</dd></div>
            </dl>
          )}
        </State>
      </Panel>
      {s && (
        <>
          <NetworkPanel s={s} reload={st.reload} />
          {s.network === "mainnet" && s.mainnet_locked && <UnlockPanel reload={st.reload} />}
          <ModePanel s={s} reload={st.reload} />
          <ProfilePanel s={s} reload={st.reload} />
        </>
      )}
      <Panel title="Active limits (read-only)">
        <LimitsTable f={lim} />
      </Panel>
    </div>
  );
}

function NetworkPanel({ s, reload }: { s: DeskStatus; reload: () => void }) {
  const [sel, setSel] = useState<Network>(s.network);
  const [confirm, setConfirm] = useState("");
  const [res, setRes] = useState<Result>(null);
  const [busy, setBusy] = useState(false);
  const changed = sel !== s.network;
  const ok = changed && confirm === sel && !busy;
  return (
    <Panel title="Network">
      <fieldset>
        <legend className="sr-only">Select network</legend>
        <div className="flex gap-4">
          {(["paper", "testnet", "mainnet"] as Network[]).map((n) => (
            <label key={n} className="flex items-center gap-1 text-sm">
              <input type="radio" name="network" value={n} checked={sel === n} onChange={() => { setSel(n); setConfirm(""); }} />
              {n}{n === s.network ? " (current)" : ""}
            </label>
          ))}
        </div>
      </fieldset>
      {changed && (
        <div className="mt-2">
          {sel === "mainnet" && <p className="mb-1 text-sm text-red-300">WARNING: mainnet uses real funds. It comes up locked, in approval mode, with tighter limits.</p>}
          <label className="text-xs text-neutral-400">Type <strong className="text-neutral-200">{sel}</strong> to confirm<br />
            <input className={inputCls} value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="off" />
          </label>{" "}
          <button className={btn} disabled={!ok} onClick={() => { setBusy(true); run(() => post("/admin/network", { network: sel, confirm }), `Network switched to ${sel}.`, setRes, () => { setConfirm(""); reload(); }).finally(() => setBusy(false)); }}>
            Switch network
          </button>
        </div>
      )}
      <ResultLine r={res} />
    </Panel>
  );
}

function UnlockPanel({ reload }: { reload: () => void }) {
  const [confirm, setConfirm] = useState("");
  const [res, setRes] = useState<Result>(null);
  const [busy, setBusy] = useState(false);
  return (
    <Panel title="Unlock mainnet" danger>
      <p className="mb-2 border-2 border-red-500 p-2 text-sm font-semibold text-red-200" role="note">
        DANGER: Unlocking mainnet allows REAL-MONEY orders on Hyperliquid mainnet. After unlock the desk is forced into approval mode with tighter limits. Every order still needs your approval and passes the risk gate.
      </p>
      <label className="text-xs text-neutral-300">Type <strong>UNLOCK MAINNET</strong> to confirm<br />
        <input className={inputCls} value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="off" />
      </label>{" "}
      <button className={`${btn} border-red-500`} disabled={confirm !== "UNLOCK MAINNET" || busy} onClick={() => { setBusy(true); run(() => post("/admin/unlock-mainnet", { confirm }), "Mainnet unlocked (approval mode).", setRes, () => { setConfirm(""); reload(); }).finally(() => setBusy(false)); }}>
        Unlock mainnet
      </button>
      <ResultLine r={res} />
    </Panel>
  );
}

function ModePanel({ s, reload }: { s: DeskStatus; reload: () => void }) {
  const [res, setRes] = useState<Result>(null);
  const [busy, setBusy] = useState(false);
  const mainnet = s.network === "mainnet";
  const set = (mode: "approval" | "auto") => { setBusy(true); run(() => post("/admin/mode", { mode }), `Mode set to ${mode}.`, setRes, reload).finally(() => setBusy(false)); };
  return (
    <Panel title="Mode">
      <div className="flex gap-4">
        {(["approval", "auto"] as const).map((m) => {
          const dis = busy || (m === "auto" && mainnet);
          return (
            <label key={m} className={`flex items-center gap-1 text-sm ${dis ? "opacity-50" : ""}`}>
              <input type="radio" name="mode" value={m} checked={s.mode === m} disabled={dis} onChange={() => set(m)} aria-describedby={m === "auto" && mainnet ? "auto-why" : undefined} />
              {m}{s.mode === m ? " (current)" : ""}
            </label>
          );
        })}
      </div>
      {mainnet && <p id="auto-why" className="mt-1 text-xs text-amber-300">Auto mode is DISABLED on mainnet: mainnet is always forced into approval mode.</p>}
      <ResultLine r={res} />
    </Panel>
  );
}

function ProfilePanel({ s, reload }: { s: DeskStatus; reload: () => void }) {
  const [res, setRes] = useState<Result>(null);
  const [busy, setBusy] = useState(false);
  const set = (profile: string) => { setBusy(true); run(() => post("/admin/model-profile", { profile }), `Model profile set to ${profile}.`, setRes, reload).finally(() => setBusy(false)); };
  return (
    <Panel title="Model profile">
      <div className="flex gap-4">
        {["free", "paid"].map((p) => (
          <label key={p} className="flex items-center gap-1 text-sm">
            <input type="radio" name="profile" value={p} checked={s.model_profile === p} disabled={busy} onChange={() => set(p)} />
            {p}{s.model_profile === p ? " (current)" : ""}
          </label>
        ))}
      </div>
      <p className="mt-1 text-xs text-neutral-400">Paid profile incurs LLM cost per run.</p>
      <ResultLine r={res} />
    </Panel>
  );
}

function LimitsTable({ f }: { f: ReturnType<typeof useApi<unknown>> }) {
  const d = f.data;
  let entries: [string, unknown][] = [];
  if (Array.isArray(d)) entries = d.map((x, i) => [String((x as Record<string, unknown>)?.name ?? i), (x as Record<string, unknown>)?.value ?? x]);
  else if (d && typeof d === "object") {
    const o = d as Record<string, unknown>;
    const inner = o.limits && typeof o.limits === "object" && !Array.isArray(o.limits) ? (o.limits as Record<string, unknown>) : o;
    entries = Object.entries(inner);
  }
  return (
    <State f={f} empty="No limits returned." isEmpty={entries.length === 0}>
      <table className={tableCls}>
        <caption className="sr-only">Active limits</caption>
        <thead><tr><th scope="col" className={th}>Limit</th><th scope="col" className={th}>Value</th></tr></thead>
        <tbody>
          {entries.map(([k, v]) => (
            <tr key={k}><td className={td}>{k}</td><td className={td}>{typeof v === "object" && v !== null ? JSON.stringify(v) : String(v)}</td></tr>
          ))}
        </tbody>
      </table>
      <p className="px-2 pt-1 text-xs text-neutral-400"><Badge text="read-only" /> Limits are set in config; neither agents nor this screen can change them.</p>
    </State>
  );
}

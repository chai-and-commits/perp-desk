"use client";
import { useState } from "react";
import { post } from "@/lib/api";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { useShell } from "./ShellContext";

export function KillSwitchButton() {
  const { refreshStatus } = useShell();
  const [open, setOpen] = useState(false);
  const [flatten, setFlatten] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const close = () => { setOpen(false); setErr(null); setFlatten(false); };
  const fire = async () => {
    setBusy(true); setErr(null);
    try { await post("/kill", { flatten }); refreshStatus(); close(); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };
  return (
    <>
      <Button variant="danger" size="sm" onClick={() => setOpen(true)} className="font-bold uppercase">Kill switch</Button>
      <Dialog open={open} title="Engage kill switch?" onClose={close} danger>
        <p className="mb-3 text-sm text-zinc-300">Cancels all open orders and blocks every new order until re-armed.</p>
        <label className="mb-3 flex items-center gap-2 text-sm">
          <input type="checkbox" checked={flatten} onChange={(e) => setFlatten(e.target.checked)} />
          Also flatten (close) all positions
        </label>
        {err && <p role="alert" className="mb-2 text-sm text-red-300">ERROR: {err}</p>}
        <div className="flex justify-end gap-2">
          <Button onClick={close} data-autofocus>Cancel</Button>
          <Button variant="danger" onClick={fire} disabled={busy}>{busy ? "Engaging…" : flatten ? "Kill and flatten" : "Engage kill switch"}</Button>
        </div>
      </Dialog>
    </>
  );
}

export function KillBanner() {
  const { status, refreshStatus } = useShell();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!status?.kill_engaged) return null;
  const rearm = async () => {
    setBusy(true); setErr(null);
    try { await post("/kill/rearm"); refreshStatus(); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };
  return (
    <div role="alert" className="flex items-center justify-center gap-4 bg-red-800 py-2 text-sm font-bold uppercase tracking-wide text-white">
      <span>KILL SWITCH ENGAGED — new orders blocked</span>
      <Button size="sm" onClick={rearm} disabled={busy}>{busy ? "Re-arming…" : "Re-arm"}</Button>
      {err && <span className="text-xs normal-case">ERROR: {err}</span>}
    </div>
  );
}

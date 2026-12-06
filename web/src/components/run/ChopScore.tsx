"use client";
import { num } from "@/lib/format";
import { Tooltip, fmtVal, tnum } from "./primitives";

type O = Record<string, unknown>;

/** Chop score is computed in code (funding extreme × open interest climbing), not by an LLM. Shape is tolerant. */
export default function ChopScore({ chop }: { chop: unknown }) {
  if (!chop || typeof chop !== "object") {
    return (
      <div className="rounded border border-zinc-800 p-3 text-xs text-zinc-500">
        Chop score: not computed yet.
      </div>
    );
  }
  const c = chop as O;
  const score = typeof c.score === "number" ? c.score : c.score == null ? NaN : Number(c.score);
  const label = typeof c.label === "string" ? c.label : null;
  const comps = (c.components ?? c.inputs ?? {}) as O;
  const entries = Object.entries(comps).filter(([, v]) => typeof v !== "object" || v === null);
  const rest = Object.entries(c).filter(([k, v]) => !["score", "label", "components", "inputs"].includes(k) && (typeof v !== "object" || v === null));
  return (
    <div className="flex flex-wrap items-start gap-4 rounded border border-zinc-700 bg-zinc-900/60 p-3">
      <div>
        <div className="text-[10px] font-semibold uppercase tracking-wider text-zinc-400">
          <Tooltip label="Chop score ⓘ">
            A crowding / chop warning computed by plain code from stored rows — no LLM involved. It combines how extreme funding is with whether open interest is
            climbing. A high score means positioning is crowded and price is likely to chop or squeeze, so agents should size down or stand aside. Low means the
            market is not crowded. Every input below comes from a stored data row as of the run time.
          </Tooltip>
        </div>
        <div className={`${tnum} text-3xl font-bold text-zinc-50`}>{isFinite(score) ? num(score, 3) : "—"}</div>
        {label && <div className="text-xs font-semibold uppercase text-amber-300">{label}</div>}
      </div>
      {(entries.length > 0 || rest.length > 0) && (
        <dl className={`grid grid-cols-[auto_auto] gap-x-4 gap-y-0.5 text-xs ${tnum}`}>
          {[...entries, ...rest].map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-zinc-500">{k.replace(/_/g, " ")}</dt>
              <dd className="text-right text-zinc-200">{fmtVal(v)}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

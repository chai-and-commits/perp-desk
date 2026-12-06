"use client";
import type { AgentStep } from "@/lib/types";
import AgentReport from "./AgentReport";
import { STATUS, normStatus } from "./Pipeline";

const pretty = (a: string) => a.replace(/_/g, " ");

/** Alternating rounds: side A on the left, side B on the right, then the manager's verdict. */
export default function DebateView({
  steps,
  sides,
  verdictAgent,
  live,
}: {
  steps: AgentStep[];
  sides: [string, string];
  verdictAgent: string;
  live: Record<string, string>;
}) {
  const turns = steps.filter((s) => s.agent !== verdictAgent).sort((a, b) => a.round - b.round || a.id - b.id);
  const verdict = steps.filter((s) => s.agent === verdictAgent).pop();
  if (!turns.length && !verdict) return <p className="text-xs text-zinc-500">Debate has not started.</p>;
  return (
    <div className="space-y-2">
      <ol className="space-y-2">
        {turns.map((t) => {
          const left = t.agent === sides[0];
          const s = STATUS[normStatus(t.status)];
          return (
            <li key={`${t.id}-${t.agent}-${t.round}`} className={`flex ${left ? "justify-start" : "justify-end"}`}>
              <div className={`w-full max-w-[75%] rounded border p-2 ${left ? "border-emerald-900 bg-emerald-950/20" : "border-rose-900 bg-rose-950/20"}`}>
                <div className="mb-1 flex justify-between text-[10px] uppercase tracking-wider text-zinc-400">
                  <span className="font-bold">
                    {left ? "▲" : "▼"} {pretty(t.agent)} · round {t.round + 1}
                  </span>
                  <span className={s.cls.split(" ")[0]}>
                    {s.icon} {s.text}
                  </span>
                </div>
                <AgentReport step={t} liveText={live[`${t.stage}:${t.agent}:${t.round}`]} />
              </div>
            </li>
          );
        })}
      </ol>
      {verdict && (
        <div className="rounded border border-sky-800 bg-sky-950/20 p-2">
          <p className="mb-1 text-[10px] font-bold uppercase tracking-wider text-sky-300">Verdict · {pretty(verdictAgent)}</p>
          <AgentReport step={verdict} liveText={live[`${verdict.stage}:${verdict.agent}:${verdict.round}`]} />
        </div>
      )}
    </div>
  );
}

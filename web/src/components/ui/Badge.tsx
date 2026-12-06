import type { ReactNode } from "react";
import { cn } from "./cn";

export type Tone = "neutral" | "green" | "red" | "amber" | "blue" | "grey";
const tones: Record<Tone, string> = {
  neutral: "border-zinc-600 text-zinc-300",
  green: "border-emerald-600 text-emerald-300 bg-emerald-950/50",
  red: "border-red-600 text-red-300 bg-red-950/60",
  amber: "border-amber-500 text-amber-300 bg-amber-950/50",
  blue: "border-sky-600 text-sky-300 bg-sky-950/50",
  grey: "border-zinc-600 text-zinc-300 bg-zinc-800",
};
export function Badge({ children, tone = "neutral", className, title }: { children: ReactNode; tone?: Tone; className?: string; title?: string }) {
  return (
    <span title={title} className={cn("inline-flex items-center gap-1 rounded border px-1.5 py-px text-[11px] font-semibold uppercase tracking-wide", tones[tone], className)}>
      {children}
    </span>
  );
}

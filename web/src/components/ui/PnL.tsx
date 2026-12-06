import { signedUsd } from "@/lib/format";
import { cn } from "./cn";
/** Signed PnL: always shows +/− sign; colour is secondary. */
export function PnL({ value, className }: { value: number | null | undefined; className?: string }) {
  const tone = value == null || value === 0 ? "text-zinc-300" : value > 0 ? "text-emerald-400" : "text-red-400";
  return <span className={cn("num", tone, className)}>{signedUsd(value)}</span>;
}

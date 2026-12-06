import { cn } from "./cn";
/** Side shown as a WORD plus arrow, never colour alone. Accepts long/short/buy/sell. */
export function SideLabel({ side, className }: { side: string; className?: string }) {
  const s = side.toLowerCase();
  const up = s === "long" || s === "buy" || s === "b";
  const word = s === "buy" || s === "b" ? "Buy" : s === "long" ? "Long" : s === "sell" || s === "a" ? "Sell" : s === "short" ? "Short" : side;
  return (
    <span className={cn("inline-flex items-center gap-1 font-semibold uppercase", up ? "text-emerald-400" : "text-red-400", className)}>
      <span aria-hidden>{up ? "▲" : "▼"}</span>
      {word}
    </span>
  );
}

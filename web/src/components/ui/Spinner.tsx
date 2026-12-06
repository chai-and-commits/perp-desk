import { cn } from "./cn";
export function Spinner({ label = "Loading", className }: { label?: string; className?: string }) {
  return (
    <span role="status" className={cn("inline-flex items-center gap-2 text-xs text-zinc-400", className)}>
      <span className="h-3 w-3 animate-spin rounded-full border-2 border-zinc-600 border-t-zinc-200" aria-hidden />
      {label}…
    </span>
  );
}
export function Skeleton({ className, rows = 1 }: { className?: string; rows?: number }) {
  return (
    <div aria-busy="true" aria-label="Loading" className="space-y-2">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className={cn("h-5 animate-pulse rounded bg-zinc-800", className)} />
      ))}
    </div>
  );
}

import { Button } from "./Button";
export function ErrorState({ error, onRetry, title = "Failed to load" }: { error: unknown; onRetry?: () => void; title?: string }) {
  const msg = error instanceof Error ? error.message : String(error ?? "Unknown error");
  return (
    <div role="alert" className="flex items-center justify-between gap-3 rounded border border-red-700 bg-red-950/40 px-3 py-2 text-sm text-red-200">
      <span><strong className="font-semibold">ERROR: {title}.</strong> <span className="break-all">{msg}</span></span>
      {onRetry && <Button size="sm" onClick={onRetry}>Retry</Button>}
    </div>
  );
}

import { Badge } from "./Badge";
export function StaleBadge({ label = "STALE", title }: { label?: string; title?: string }) {
  return <Badge tone="amber" title={title ?? "Data may be out of date"}>⚠ {label}</Badge>;
}

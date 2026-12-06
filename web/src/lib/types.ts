// Mirrors docs/API.md. Shared by every page; extend, don't fork.
export type Network = "paper" | "testnet" | "mainnet";

export interface FeedStatus { feed: string; symbol: string; status: "ok" | "stale" | "disconnected" | "unknown"; last_msg_at: string | null; age_s: number | null }
export interface DeskStatus {
  network: Network; model_profile: string; kill_engaged: boolean; trading_unlocked: boolean;
  mode: "approval" | "auto"; mainnet_locked: boolean; feeds: FeedStatus[]; open_gaps: number; symbols: string[];
}
export interface GateCheck { name: string; passed: boolean; detail: string; limit: number | string | null; value: number | string | null }
export interface GateResult { passed: boolean; checks: GateCheck[]; network: Network; reason?: string }
export interface Evidence { label: string; value: number | string; source_table: string; source_id: string }
export interface Intent {
  id: string; run_id: string | null; network: Network; symbol: string; side: "buy" | "sell"; notional_usd: number;
  order_type: "limit" | "market"; limit_px: number | null; leverage: number; stop_loss: number | null;
  take_profit: number | null; reduce_only: boolean; tif: string; thesis: string; invalidation: string;
  evidence: Evidence[] | null; pm_decision: string | null; pm_notional: number | null; pm_reason: string | null;
  status: string; created_at: string;
}
export interface Run {
  id: string; symbol: string; network: Network; status: string; outcome: string | null; model_profile: string;
  cost_usd: number; tokens_in: number; tokens_out: number; started_at: string; finished_at: string | null; as_of: string;
}
export interface AgentStep {
  id: number; run_id: string; stage: string; agent: string; round: number; model: string | null; status: string;
  output: unknown; raw_text: string | null; tokens_in: number; tokens_out: number; cost_usd: number; latency_ms: number | null;
}
export interface Position {
  symbol: string; size: number; side: "long" | "short"; entry_px: number; mark_px: number; liquidation_px: number | null;
  unrealized_pnl: number; funding_paid: number; leverage: number; notional_usd: number;
}
export interface Order {
  id: string; client_order_id: string; network: Network; kind: string; symbol: string; side: string; size: number;
  limit_px: number | null; trigger_px: number | null; order_type: string; reduce_only: boolean; state: string;
  venue_order_id: string | null; filled_size: number; avg_fill_px: number | null; latency_ms: number | null; created_at: string;
}
export interface Fill { id: number; network: Network; order_id: string | null; symbol: string; side: string; px: number; size: number; fee_usd: number; closed_pnl: number | null; ts: string }
export interface DeskEvent { type: string; network: Network; run_id?: string; order_id?: string; data: Record<string, unknown>; ts: string }

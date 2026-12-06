-- 010_data_backfill.sql (data, C1): indexes for backfill gap detection and feed health.
-- Open gaps are read by feed_health() and resolved by the backfill; keep that lookup cheap.
CREATE INDEX IF NOT EXISTS data_gaps_open ON data_gaps (dataset, symbol, gap_start) WHERE resolved_at IS NULL;
-- Time-range scans per symbol (as_of reads, gap detection) on funding.
CREATE INDEX IF NOT EXISTS funding_symbol_time_desc ON funding (symbol, time DESC);

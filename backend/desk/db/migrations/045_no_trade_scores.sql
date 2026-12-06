-- 045: lightweight scoring of no-trade runs (the move that was avoided), so the PM sees both sides.
CREATE TABLE IF NOT EXISTS no_trade_scores (
    run_id            UUID        PRIMARY KEY REFERENCES runs(id),
    network           TEXT        NOT NULL,
    symbol            TEXT        NOT NULL,
    horizon_hours     INTEGER     NOT NULL,
    entry_px          NUMERIC     NOT NULL,
    exit_px           NUMERIC     NOT NULL,
    signed_return_pct NUMERIC     NOT NULL,   -- (exit/entry - 1) * 100
    abs_return_pct    NUMERIC     NOT NULL,   -- size of the move that was avoided
    scored_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

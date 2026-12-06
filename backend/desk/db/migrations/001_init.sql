-- 001_init.sql: core schema shared by every module.
-- Migration number ranges per area (add new files, never edit an applied one):
--   001-009 core (scaffold)   010-019 data   020-029 execution   030-039 risk
--   040-049 agents/llm        050-059 api    060-069 chat/evals
-- Every network-specific row carries `network` (paper | testnet | mainnet) so records never mix.

-- ---------------- market data (public; sourced from mainnet) ----------------
CREATE TABLE IF NOT EXISTS candles (
    symbol      TEXT        NOT NULL,
    interval    TEXT        NOT NULL,          -- '1h', '15m', ...
    open_time   TIMESTAMPTZ NOT NULL,
    close_time  TIMESTAMPTZ NOT NULL,
    open        NUMERIC     NOT NULL,
    high        NUMERIC     NOT NULL,
    low         NUMERIC     NOT NULL,
    close       NUMERIC     NOT NULL,
    volume      NUMERIC     NOT NULL,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (symbol, interval, open_time)
);

CREATE TABLE IF NOT EXISTS funding (
    symbol      TEXT        NOT NULL,
    time        TIMESTAMPTZ NOT NULL,          -- funding timestamp from venue
    rate        NUMERIC     NOT NULL,          -- hourly funding rate (HL pays hourly)
    premium     NUMERIC,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (symbol, time)
);

-- Point-in-time snapshots of mark, oracle, OI and predicted funding (from WS / metaAndAssetCtxs)
CREATE TABLE IF NOT EXISTS market_snapshots (
    id            BIGSERIAL PRIMARY KEY,
    symbol        TEXT        NOT NULL,
    ts            TIMESTAMPTZ NOT NULL,        -- time the venue message was received
    mark_px       NUMERIC     NOT NULL,
    oracle_px     NUMERIC,
    mid_px        NUMERIC,
    open_interest NUMERIC,
    funding_rate  NUMERIC,
    day_volume    NUMERIC,
    UNIQUE (symbol, ts)
);
CREATE INDEX IF NOT EXISTS market_snapshots_symbol_ts ON market_snapshots (symbol, ts DESC);

CREATE TABLE IF NOT EXISTS book_snapshots (
    id     BIGSERIAL PRIMARY KEY,
    symbol TEXT        NOT NULL,
    ts     TIMESTAMPTZ NOT NULL,
    bids   JSONB       NOT NULL,               -- [[px, sz], ...] best first
    asks   JSONB       NOT NULL,
    UNIQUE (symbol, ts)
);

CREATE TABLE IF NOT EXISTS news (
    id           BIGSERIAL PRIMARY KEY,
    source       TEXT        NOT NULL,
    guid         TEXT        NOT NULL UNIQUE,
    title        TEXT        NOT NULL,
    url          TEXT,
    summary      TEXT,
    symbols      TEXT[]      NOT NULL DEFAULT '{}',
    published_at TIMESTAMPTZ NOT NULL,
    ingested_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS news_published ON news (published_at DESC);

-- Resumable backfill cursors
CREATE TABLE IF NOT EXISTS backfill_progress (
    job        TEXT        NOT NULL,           -- 'candles:1h', 'funding'
    symbol     TEXT        NOT NULL,
    cursor_ts  TIMESTAMPTZ NOT NULL,           -- everything before this is complete
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (job, symbol)
);

CREATE TABLE IF NOT EXISTS feed_status (
    feed        TEXT        NOT NULL,          -- 'ws:allMids', 'ws:l2Book', 'rss:coindesk', ...
    symbol      TEXT        NOT NULL DEFAULT '*',
    last_msg_at TIMESTAMPTZ,
    status      TEXT        NOT NULL DEFAULT 'unknown',  -- ok | stale | disconnected | unknown
    detail      TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (feed, symbol)
);

CREATE TABLE IF NOT EXISTS data_gaps (
    id          BIGSERIAL PRIMARY KEY,
    dataset     TEXT        NOT NULL,          -- 'candles:1h', 'funding'
    symbol      TEXT        NOT NULL,
    gap_start   TIMESTAMPTZ NOT NULL,
    gap_end     TIMESTAMPTZ NOT NULL,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at TIMESTAMPTZ,
    UNIQUE (dataset, symbol, gap_start)
);

-- ---------------- agent runs ----------------
CREATE TABLE IF NOT EXISTS runs (
    id             UUID        PRIMARY KEY,
    network        TEXT        NOT NULL,
    symbol         TEXT        NOT NULL,
    as_of          TIMESTAMPTZ NOT NULL,       -- agents never see data stamped after this
    model_profile  TEXT        NOT NULL,
    status         TEXT        NOT NULL,       -- running | completed | no_trade | failed | budget_exceeded
    trigger        TEXT        NOT NULL DEFAULT 'manual',  -- manual | chat | schedule | eval
    chop_score     JSONB,                      -- C2 score with inputs, computed in code
    outcome        TEXT,                       -- 'intent' | 'no_trade'
    tokens_in      INTEGER     NOT NULL DEFAULT 0,
    tokens_out     INTEGER     NOT NULL DEFAULT 0,
    cost_usd       NUMERIC     NOT NULL DEFAULT 0,
    budget_usd     NUMERIC,
    budget_tokens  INTEGER,
    error          TEXT,
    started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS runs_started ON runs (started_at DESC);

CREATE TABLE IF NOT EXISTS agent_steps (
    id          BIGSERIAL PRIMARY KEY,
    run_id      UUID        NOT NULL REFERENCES runs(id),
    stage       TEXT        NOT NULL,          -- analysts | debate | trader | risk_debate | portfolio_manager
    agent       TEXT        NOT NULL,          -- role name, e.g. 'bull', 'market_analyst'
    round       INTEGER     NOT NULL DEFAULT 0,
    provider    TEXT,
    model       TEXT,
    status      TEXT        NOT NULL,          -- running | done | failed | repaired
    output      JSONB,                         -- validated structured output
    raw_text    TEXT,
    tool_calls  JSONB,                         -- [{tool, args, result_ref}] for traceability
    tokens_in   INTEGER     NOT NULL DEFAULT 0,
    tokens_out  INTEGER     NOT NULL DEFAULT 0,
    cost_usd    NUMERIC     NOT NULL DEFAULT 0,
    latency_ms  INTEGER,
    attempts    INTEGER     NOT NULL DEFAULT 1,
    error       TEXT,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS agent_steps_run ON agent_steps (run_id, id);

-- Trader output + PM decision. One row per run that reached the trader.
CREATE TABLE IF NOT EXISTS intents (
    id             UUID        PRIMARY KEY,
    run_id         UUID        REFERENCES runs(id),     -- null for chat-originated intents
    network        TEXT        NOT NULL,
    origin         TEXT        NOT NULL DEFAULT 'pipeline',  -- pipeline | chat | operator
    symbol         TEXT        NOT NULL,
    side           TEXT        NOT NULL,       -- buy | sell
    notional_usd   NUMERIC     NOT NULL,
    order_type     TEXT        NOT NULL,       -- limit | market
    limit_px       NUMERIC,
    leverage       NUMERIC     NOT NULL,
    stop_loss      NUMERIC,
    take_profit    NUMERIC,
    reduce_only    BOOLEAN     NOT NULL DEFAULT false,
    tif            TEXT        NOT NULL,       -- Gtc | Ioc | Alo
    thesis         TEXT        NOT NULL,
    invalidation   TEXT        NOT NULL,
    evidence       JSONB,                      -- [{label, value, source: {table, id}}]
    pm_decision    TEXT,                       -- approve | resize | reject
    pm_notional    NUMERIC,                    -- final notional after PM resize
    pm_reason      TEXT,
    status         TEXT        NOT NULL DEFAULT 'proposed',
        -- proposed | gate_rejected | pending_approval | approved | rejected_by_human | submitted | pm_rejected
    approved_by    TEXT,
    approved_at    TIMESTAMPTZ,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Every gate decision, pass or reject. Append-only (trigger below).
CREATE TABLE IF NOT EXISTS gate_decisions (
    id         BIGSERIAL PRIMARY KEY,
    network    TEXT        NOT NULL,
    intent_id  UUID        REFERENCES intents(id),
    order_id   UUID,
    passed     BOOLEAN     NOT NULL,
    checks     JSONB       NOT NULL,           -- [{name, passed, detail, limit, value}]
    reason     TEXT,
    md_ts      TIMESTAMPTZ,                    -- timestamp of last market-data msg the gate used
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------- execution ----------------
CREATE TABLE IF NOT EXISTS orders (
    id               UUID        PRIMARY KEY,
    client_order_id  TEXT        NOT NULL,     -- 0x-prefixed 16-byte hex (HL cloid)
    network          TEXT        NOT NULL,
    intent_id        UUID        REFERENCES intents(id),
    parent_order_id  UUID        REFERENCES orders(id),   -- stop/tp children point to entry
    kind             TEXT        NOT NULL,     -- entry | stop | take_profit | close | flatten
    symbol           TEXT        NOT NULL,
    side             TEXT        NOT NULL,
    size             NUMERIC     NOT NULL,     -- in coin, rounded to szDecimals
    limit_px         NUMERIC,                  -- rounded to tick
    trigger_px       NUMERIC,
    order_type       TEXT        NOT NULL,
    reduce_only      BOOLEAN     NOT NULL DEFAULT false,
    tif              TEXT,
    state            TEXT        NOT NULL,
        -- intent | checked | submitted | acknowledged | partially_filled | filled | cancelled | rejected | expired
    venue_order_id   TEXT,
    filled_size      NUMERIC     NOT NULL DEFAULT 0,
    avg_fill_px      NUMERIC,
    md_ts            TIMESTAMPTZ,              -- last market-data message the gate used
    submitted_at     TIMESTAMPTZ,
    acked_at         TIMESTAMPTZ,
    latency_ms       INTEGER,                  -- acked_at - md_ts
    error            TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (network, client_order_id)
);
CREATE INDEX IF NOT EXISTS orders_network_state ON orders (network, state);

CREATE TABLE IF NOT EXISTS order_events (
    id         BIGSERIAL PRIMARY KEY,
    order_id   UUID        NOT NULL REFERENCES orders(id),
    network    TEXT        NOT NULL,
    from_state TEXT,
    to_state   TEXT        NOT NULL,
    payload    JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS fills (
    id            BIGSERIAL PRIMARY KEY,
    network       TEXT        NOT NULL,
    order_id      UUID        REFERENCES orders(id),
    venue_fill_id TEXT        NOT NULL,        -- HL tid / hash
    symbol        TEXT        NOT NULL,
    side          TEXT        NOT NULL,
    px            NUMERIC     NOT NULL,
    size          NUMERIC     NOT NULL,
    fee_usd       NUMERIC     NOT NULL DEFAULT 0,
    closed_pnl    NUMERIC,
    ts            TIMESTAMPTZ NOT NULL,
    UNIQUE (network, venue_fill_id)
);

CREATE TABLE IF NOT EXISTS account_snapshots (
    id             BIGSERIAL PRIMARY KEY,
    network        TEXT        NOT NULL,
    ts             TIMESTAMPTZ NOT NULL DEFAULT now(),
    equity_usd     NUMERIC     NOT NULL,
    margin_used    NUMERIC,
    positions      JSONB       NOT NULL,       -- [{symbol, size, entry_px, mark_px, liq_px, upnl, funding_paid, leverage}]
    funding_paid   NUMERIC
);

CREATE TABLE IF NOT EXISTS reconciliations (
    id          BIGSERIAL PRIMARY KEY,
    network     TEXT        NOT NULL,
    ran_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    differences JSONB       NOT NULL,          -- [{kind, symbol, local, venue}]
    resolved    BOOLEAN     NOT NULL DEFAULT false
);

-- Decision scoring after a fixed horizon (fees + funding included)
CREATE TABLE IF NOT EXISTS decision_scores (
    intent_id     UUID        PRIMARY KEY REFERENCES intents(id),
    horizon_hours INTEGER     NOT NULL,
    entry_px      NUMERIC     NOT NULL,
    exit_px       NUMERIC     NOT NULL,
    gross_pnl_usd NUMERIC     NOT NULL,
    fees_usd      NUMERIC     NOT NULL,
    funding_usd   NUMERIC     NOT NULL,
    net_pnl_usd   NUMERIC     NOT NULL,
    scored_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------- desk control (operator only) ----------------
CREATE TABLE IF NOT EXISTS desk_state (
    network           TEXT PRIMARY KEY,
    kill_engaged      BOOLEAN     NOT NULL DEFAULT false,
    trading_unlocked  BOOLEAN     NOT NULL DEFAULT true,   -- mainnet row seeded false
    mode              TEXT        NOT NULL DEFAULT 'approval',  -- approval | auto
    updated_by        TEXT,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO desk_state (network, trading_unlocked) VALUES
    ('paper', true), ('testnet', true), ('mainnet', false)
ON CONFLICT (network) DO NOTHING;

-- Operator-set active network (overrides DESK_NETWORK env when present). Written only by admin API/CLI.
CREATE TABLE IF NOT EXISTS operator_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT        NOT NULL,
    updated_by TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Chat write confirmations: server-issued, single use, only redeemable by the UI confirm card.
CREATE TABLE IF NOT EXISTS chat_confirmations (
    token      TEXT PRIMARY KEY,
    network    TEXT        NOT NULL,
    action     TEXT        NOT NULL,           -- run_analysis | reduce_position | kill_switch
    params     JSONB       NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    used_at    TIMESTAMPTZ
);

-- Append-only audit trail of every write, gate decision and control action.
CREATE TABLE IF NOT EXISTS audit_log (
    id         BIGSERIAL PRIMARY KEY,
    ts         TIMESTAMPTZ NOT NULL DEFAULT now(),
    network    TEXT        NOT NULL,
    actor      TEXT        NOT NULL,           -- 'operator:admin', 'agent:trader', 'chat', 'system', 'cli'
    action     TEXT        NOT NULL,
    run_id     UUID,
    order_id   UUID,
    payload    JSONB
);

CREATE OR REPLACE FUNCTION forbid_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log;
CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

DROP TRIGGER IF EXISTS gate_decisions_append_only ON gate_decisions;
CREATE TRIGGER gate_decisions_append_only BEFORE UPDATE OR DELETE ON gate_decisions
    FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

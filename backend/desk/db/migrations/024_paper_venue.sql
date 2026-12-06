CREATE TABLE IF NOT EXISTS paper_account (
    id              INT PRIMARY KEY CHECK (id = 1),
    cash            NUMERIC     NOT NULL,
    last_funding_ts TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS paper_orders (
    id              BIGSERIAL PRIMARY KEY,
    cloid           TEXT        NOT NULL UNIQUE,
    symbol          TEXT        NOT NULL,
    side            TEXT        NOT NULL,
    size            NUMERIC     NOT NULL,
    filled_size     NUMERIC     NOT NULL DEFAULT 0,
    avg_px          NUMERIC,
    limit_px        NUMERIC,
    trigger_px      NUMERIC,
    order_type      TEXT        NOT NULL,
    tif             TEXT        NOT NULL DEFAULT 'Gtc',
    reduce_only     BOOLEAN     NOT NULL DEFAULT FALSE,
    status          TEXT        NOT NULL,   -- resting | filled | cancelled | rejected | expired
    error           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS paper_orders_status ON paper_orders (status);

CREATE TABLE IF NOT EXISTS paper_positions (
    symbol       TEXT PRIMARY KEY,
    size         NUMERIC NOT NULL,           -- signed
    entry_px     NUMERIC NOT NULL,
    realized_pnl NUMERIC NOT NULL DEFAULT 0,
    funding_paid NUMERIC NOT NULL DEFAULT 0,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS paper_fills (
    id         BIGSERIAL PRIMARY KEY,
    order_id   BIGINT      NOT NULL REFERENCES paper_orders(id),
    cloid      TEXT        NOT NULL,
    symbol     TEXT        NOT NULL,
    side       TEXT        NOT NULL,
    px         NUMERIC     NOT NULL,
    size       NUMERIC     NOT NULL,
    fee_usd    NUMERIC     NOT NULL,
    closed_pnl NUMERIC,
    ts         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS paper_fills_ts ON paper_fills (ts);

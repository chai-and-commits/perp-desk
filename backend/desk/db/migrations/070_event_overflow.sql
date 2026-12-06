-- DeskEvents too large for a NOTIFY payload (8000 bytes) are parked here; the notification carries the id.
CREATE TABLE IF NOT EXISTS event_overflow (
    id         BIGSERIAL PRIMARY KEY,
    payload    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS event_overflow_created_at ON event_overflow (created_at);

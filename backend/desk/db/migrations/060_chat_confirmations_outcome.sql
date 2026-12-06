-- 060: record how a chat confirmation ended (confirmed vs cancelled) and what it produced.
-- chat_confirmations itself lives in 001_init.sql; these columns are additive.
ALTER TABLE chat_confirmations ADD COLUMN IF NOT EXISTS summary      TEXT;
ALTER TABLE chat_confirmations ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMPTZ;
ALTER TABLE chat_confirmations ADD COLUMN IF NOT EXISTS used_by      TEXT;
ALTER TABLE chat_confirmations ADD COLUMN IF NOT EXISTS result       JSONB;
CREATE INDEX IF NOT EXISTS chat_confirmations_open
    ON chat_confirmations (network, expires_at) WHERE used_at IS NULL;

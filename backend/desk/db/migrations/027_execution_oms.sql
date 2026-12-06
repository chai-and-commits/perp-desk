-- 027_execution_oms.sql: lookup indexes used by the OMS (C4).
-- orders / intents / gate_decisions / order_events are defined in 001_init.sql; this only adds access paths.
CREATE INDEX IF NOT EXISTS orders_intent ON orders (intent_id);
CREATE INDEX IF NOT EXISTS orders_parent ON orders (parent_order_id);
CREATE INDEX IF NOT EXISTS order_events_order ON order_events (order_id, id);
CREATE INDEX IF NOT EXISTS gate_decisions_intent ON gate_decisions (intent_id, id);
CREATE INDEX IF NOT EXISTS intents_network_status ON intents (network, status);

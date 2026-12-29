CREATE TABLE webhook_payloads (
  run_id TEXT PRIMARY KEY,
  source TEXT NOT NULL,
  subject TEXT NOT NULL,
  received_at TEXT NOT NULL,
  payload_json TEXT NOT NULL
);
CREATE INDEX idx_webhook_payloads_received ON webhook_payloads(received_at);

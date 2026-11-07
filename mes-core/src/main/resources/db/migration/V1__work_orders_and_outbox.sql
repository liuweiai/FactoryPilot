CREATE TABLE mes_work_orders (
  id VARCHAR(40) PRIMARY KEY,
  run_id VARCHAR(64),
  device_id VARCHAR(64) NOT NULL,
  line_id VARCHAR(32) NOT NULL,
  title VARCHAR(160) NOT NULL,
  description TEXT NOT NULL,
  priority VARCHAR(8) NOT NULL,
  status VARCHAR(32) NOT NULL,
  assignee VARCHAR(100),
  version BIGINT NOT NULL,
  created_by VARCHAR(100) NOT NULL,
  created_at BIGINT NOT NULL,
  updated_at BIGINT NOT NULL,
  CONSTRAINT uq_mes_order_run_device UNIQUE (run_id, device_id)
);
CREATE INDEX ix_mes_orders_status_created ON mes_work_orders(status, created_at);
CREATE INDEX ix_mes_orders_created ON mes_work_orders(created_at, id);
CREATE TABLE mes_work_order_history (
  id VARCHAR(40) PRIMARY KEY,
  order_id VARCHAR(40) NOT NULL,
  action VARCHAR(40) NOT NULL,
  from_status VARCHAR(32),
  to_status VARCHAR(32) NOT NULL,
  actor VARCHAR(100) NOT NULL,
  comment VARCHAR(1000) NOT NULL,
  version BIGINT NOT NULL,
  created_at BIGINT NOT NULL,
  CONSTRAINT fk_history_order FOREIGN KEY(order_id) REFERENCES mes_work_orders(id)
);
CREATE INDEX ix_mes_history_order ON mes_work_order_history(order_id, version);
CREATE TABLE mes_idempotency (
  scope VARCHAR(200) NOT NULL,
  request_key VARCHAR(128) NOT NULL,
  fingerprint VARCHAR(64) NOT NULL,
  response_json TEXT NOT NULL,
  created_at BIGINT NOT NULL,
  PRIMARY KEY(scope, request_key)
);
CREATE TABLE mes_outbox (
  id VARCHAR(40) PRIMARY KEY,
  aggregate_id VARCHAR(40) NOT NULL,
  aggregate_version BIGINT NOT NULL,
  event_type VARCHAR(64) NOT NULL,
  payload TEXT NOT NULL,
  status VARCHAR(16) NOT NULL,
  attempts INT NOT NULL,
  available_at BIGINT NOT NULL,
  lease_until BIGINT NOT NULL,
  lease_owner VARCHAR(40),
  last_error VARCHAR(500),
  created_at BIGINT NOT NULL,
  delivered_at BIGINT
);
CREATE INDEX ix_mes_outbox_dispatch ON mes_outbox(status, available_at, lease_until);
CREATE UNIQUE INDEX uq_mes_outbox_aggregate_version ON mes_outbox(aggregate_id, aggregate_version);

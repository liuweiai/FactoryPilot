-- Idempotency-Key is opaque and case-sensitive. Retain all V1 data.
ALTER TABLE mes_idempotency
    MODIFY COLUMN scope VARCHAR(200) CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin NOT NULL,
    MODIFY COLUMN request_key VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin NOT NULL;

-- available_at is not constrained when recovering an expired lease.
CREATE INDEX ix_mes_outbox_expired_lease ON mes_outbox(status, lease_until);
CREATE INDEX ix_mes_outbox_created ON mes_outbox(created_at, id);

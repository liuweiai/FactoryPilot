-- H2 VARCHAR comparison is case-sensitive by default; no key conversion
-- is needed. Existing V1 keys and responses remain untouched.
CREATE INDEX ix_mes_outbox_expired_lease ON mes_outbox(status, lease_until);
CREATE INDEX ix_mes_outbox_created ON mes_outbox(created_at, id);

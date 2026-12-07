-- Declared service schema SHA256 4a07247111e6d35d29f5e2e65c39480bbac70e8552250c2c833743870e077f0f

CREATE TABLE adapter_meta(version BIGINT PRIMARY KEY CHECK(version=1));

CREATE TABLE adapter_snapshots(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,
 mapping_hash TEXT NOT NULL,fetched_at TEXT NOT NULL,body_json TEXT NOT NULL
);

CREATE INDEX adapter_snapshot_scope ON adapter_snapshots(tenant_id,farm_id,mapping_hash,fetched_at);

CREATE TABLE adapter_authorizations(
 tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,mapping_hash TEXT NOT NULL,
 eligible BIGINT NOT NULL CHECK(eligible IN(0,1)),checked_at TEXT NOT NULL,
 request_sequence BIGINT NOT NULL CHECK(request_sequence>=1),
 decision_sequence BIGINT NOT NULL CHECK(decision_sequence>=0),
 PRIMARY KEY(tenant_id,farm_id,mapping_hash)
);

CREATE TRIGGER adapter_snapshot_no_update BEFORE UPDATE ON adapter_snapshots FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER adapter_snapshot_no_delete BEFORE DELETE ON adapter_snapshots FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

INSERT INTO adapter_meta VALUES (1);

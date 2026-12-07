CREATE TABLE IF NOT EXISTS adapter_meta(version INTEGER PRIMARY KEY CHECK(version=1));
INSERT OR IGNORE INTO adapter_meta VALUES(1);
CREATE TABLE IF NOT EXISTS adapter_snapshots(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,
 mapping_hash TEXT NOT NULL,fetched_at TEXT NOT NULL,body_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS adapter_snapshot_scope ON adapter_snapshots(tenant_id,farm_id,mapping_hash,fetched_at);
CREATE TABLE IF NOT EXISTS adapter_authorizations(
 tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,mapping_hash TEXT NOT NULL,
 eligible INTEGER NOT NULL CHECK(eligible IN(0,1)),checked_at TEXT NOT NULL,
 request_sequence INTEGER NOT NULL CHECK(request_sequence>=1),
 decision_sequence INTEGER NOT NULL CHECK(decision_sequence>=0),
 PRIMARY KEY(tenant_id,farm_id,mapping_hash)
);
CREATE TRIGGER IF NOT EXISTS adapter_snapshot_no_update BEFORE UPDATE ON adapter_snapshots BEGIN SELECT RAISE(ABORT,'context snapshots are immutable'); END;
CREATE TRIGGER IF NOT EXISTS adapter_snapshot_no_delete BEFORE DELETE ON adapter_snapshots BEGIN SELECT RAISE(ABORT,'context snapshots are immutable'); END;

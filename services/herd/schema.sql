PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS herd_meta (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
INSERT OR IGNORE INTO herd_meta(name, value) VALUES ('schema_version', '1');

CREATE TABLE IF NOT EXISTS animals (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    tag TEXT NOT NULL,
    tag_key TEXT NOT NULL,
    species TEXT NOT NULL CHECK (species IN ('cattle', 'sheep', 'goat')),
    sex TEXT NOT NULL CHECK (sex IN ('female', 'male', 'unknown')),
    breed TEXT,
    birth_json TEXT NOT NULL,
    dam_id TEXT,
    sire_id TEXT,
    recorded_at TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version = 1),
    UNIQUE (tenant_id, farm_id, tag_key),
    UNIQUE (tenant_id, farm_id, id),
    FOREIGN KEY (tenant_id, farm_id, dam_id) REFERENCES animals(tenant_id, farm_id, id),
    FOREIGN KEY (tenant_id, farm_id, sire_id) REFERENCES animals(tenant_id, farm_id, id)
);

CREATE TABLE IF NOT EXISTS weights (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    animal_id TEXT NOT NULL,
    original_quantity TEXT NOT NULL,
    original_unit TEXT NOT NULL CHECK (original_unit IN ('kg', 'g')),
    quantity_kg TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    method TEXT NOT NULL,
    source TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version = 1),
    FOREIGN KEY (tenant_id, farm_id, animal_id) REFERENCES animals(tenant_id, farm_id, id)
);
CREATE INDEX IF NOT EXISTS weights_animal_scope
    ON weights(tenant_id, farm_id, animal_id, recorded_at, id);

CREATE TABLE IF NOT EXISTS herd_idempotency (
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, farm_id, actor_id, endpoint, key)
);

CREATE TABLE IF NOT EXISTS herd_audit (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    request_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS weights_no_update
BEFORE UPDATE ON weights BEGIN SELECT RAISE(ABORT, 'weights are append-only'); END;
CREATE TRIGGER IF NOT EXISTS weights_no_delete
BEFORE DELETE ON weights BEGIN SELECT RAISE(ABORT, 'weights are append-only'); END;
CREATE TRIGGER IF NOT EXISTS herd_audit_no_update
BEFORE UPDATE ON herd_audit BEGIN SELECT RAISE(ABORT, 'audit is immutable'); END;
CREATE TRIGGER IF NOT EXISTS herd_audit_no_delete
BEFORE DELETE ON herd_audit BEGIN SELECT RAISE(ABORT, 'audit is immutable'); END;

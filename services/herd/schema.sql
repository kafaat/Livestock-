PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS herd_meta (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
INSERT OR IGNORE INTO herd_meta(name, value) VALUES ('schema_version', '2');

CREATE TABLE IF NOT EXISTS animals (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    tag TEXT,
    tag_key TEXT,
    species TEXT NOT NULL CHECK (species IN ('cattle', 'sheep', 'goat')),
    sex TEXT NOT NULL CHECK (sex IN ('female', 'male', 'unknown')),
    breed TEXT,
    birth_json TEXT NOT NULL,
    dam_id TEXT,
    sire_id TEXT,
    recorded_at TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    purpose TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','dead','sold','transferred')),
    lifecycle_at TEXT,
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

CREATE TABLE IF NOT EXISTS core_facts (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    result_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS core_fact_subject ON core_facts(tenant_id,farm_id,kind,subject_id,occurred_at,id);

CREATE TABLE IF NOT EXISTS core_groups (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    name TEXT NOT NULL,
    species TEXT NOT NULL CHECK (species IN ('cattle','goat','sheep')),
    UNIQUE (tenant_id,farm_id,id)
);
CREATE TABLE IF NOT EXISTS core_group_states (
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    counted_headcount INTEGER CHECK (counted_headcount >= 0),
    effective_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id,farm_id,group_id,version),
    FOREIGN KEY (tenant_id,farm_id,group_id) REFERENCES core_groups(tenant_id,farm_id,id)
);
CREATE TABLE IF NOT EXISTS core_memberships (
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    animal_id TEXT NOT NULL,
    animal_version INTEGER NOT NULL,
    group_id TEXT,
    effective_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id,farm_id,animal_id,animal_version),
    FOREIGN KEY (tenant_id,farm_id,animal_id) REFERENCES animals(tenant_id,farm_id,id),
    FOREIGN KEY (tenant_id,farm_id,group_id) REFERENCES core_groups(tenant_id,farm_id,id)
);
CREATE TABLE IF NOT EXISTS core_identifiers (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    animal_id TEXT NOT NULL,
    animal_version INTEGER NOT NULL,
    old_tag TEXT,
    new_tag TEXT,
    reason TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    UNIQUE (tenant_id,farm_id,animal_id,animal_version),
    FOREIGN KEY (tenant_id,farm_id,animal_id) REFERENCES animals(tenant_id,farm_id,id)
);
CREATE TRIGGER IF NOT EXISTS core_facts_no_update
BEFORE UPDATE ON core_facts BEGIN SELECT RAISE(ABORT, 'immutable core history'); END;
CREATE TRIGGER IF NOT EXISTS core_facts_no_delete
BEFORE DELETE ON core_facts BEGIN SELECT RAISE(ABORT, 'immutable core history'); END;
CREATE TRIGGER IF NOT EXISTS core_group_states_no_update
BEFORE UPDATE ON core_group_states BEGIN SELECT RAISE(ABORT, 'immutable core history'); END;
CREATE TRIGGER IF NOT EXISTS core_group_states_no_delete
BEFORE DELETE ON core_group_states BEGIN SELECT RAISE(ABORT, 'immutable core history'); END;
CREATE TRIGGER IF NOT EXISTS core_memberships_no_update
BEFORE UPDATE ON core_memberships BEGIN SELECT RAISE(ABORT, 'immutable core history'); END;
CREATE TRIGGER IF NOT EXISTS core_memberships_no_delete
BEFORE DELETE ON core_memberships BEGIN SELECT RAISE(ABORT, 'immutable core history'); END;
CREATE TRIGGER IF NOT EXISTS core_identifiers_no_update
BEFORE UPDATE ON core_identifiers BEGIN SELECT RAISE(ABORT, 'immutable core history'); END;
CREATE TRIGGER IF NOT EXISTS core_identifiers_no_delete
BEFORE DELETE ON core_identifiers BEGIN SELECT RAISE(ABORT, 'immutable core history'); END;
CREATE TRIGGER IF NOT EXISTS core_groups_no_update
BEFORE UPDATE ON core_groups BEGIN SELECT RAISE(ABORT, 'immutable core history'); END;
CREATE TRIGGER IF NOT EXISTS core_groups_no_delete
BEFORE DELETE ON core_groups BEGIN SELECT RAISE(ABORT, 'immutable core history'); END;

CREATE TABLE IF NOT EXISTS core_operation_ids (
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    PRIMARY KEY (tenant_id,farm_id,operation_id)
);

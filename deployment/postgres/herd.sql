-- Declared service schema SHA256 b8effb9ba758c62558fff5a235d28eaff4f7b5c5e6721ea0732b8d5ed99e6138

CREATE TABLE herd_meta (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE animals (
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
    version BIGINT NOT NULL CHECK (version >= 1),
    purpose TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','dead','sold','transferred')),
    lifecycle_at TEXT,
    UNIQUE (tenant_id, farm_id, tag_key),
    UNIQUE (tenant_id, farm_id, id),
    FOREIGN KEY (tenant_id, farm_id, dam_id) REFERENCES animals(tenant_id, farm_id, id),
    FOREIGN KEY (tenant_id, farm_id, sire_id) REFERENCES animals(tenant_id, farm_id, id)
);

CREATE TABLE weights (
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
    version BIGINT NOT NULL CHECK (version = 1),
    FOREIGN KEY (tenant_id, farm_id, animal_id) REFERENCES animals(tenant_id, farm_id, id)
);

CREATE INDEX weights_animal_scope
    ON weights(tenant_id, farm_id, animal_id, recorded_at, id);

CREATE TABLE herd_idempotency (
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

CREATE TABLE herd_audit (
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

CREATE TRIGGER weights_no_update BEFORE UPDATE ON weights FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER weights_no_delete BEFORE DELETE ON weights FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER herd_audit_no_update BEFORE UPDATE ON herd_audit FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER herd_audit_no_delete BEFORE DELETE ON herd_audit FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TABLE core_facts (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    result_json TEXT NOT NULL
);

CREATE INDEX core_fact_subject ON core_facts(tenant_id,farm_id,kind,subject_id,occurred_at,id);

CREATE TABLE core_groups (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    name TEXT NOT NULL,
    species TEXT NOT NULL CHECK (species IN ('cattle','goat','sheep')),
    UNIQUE (tenant_id,farm_id,id)
);

CREATE TABLE core_group_states (
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    version BIGINT NOT NULL CHECK (version >= 1),
    counted_headcount BIGINT CHECK (counted_headcount >= 0),
    effective_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id,farm_id,group_id,version),
    FOREIGN KEY (tenant_id,farm_id,group_id) REFERENCES core_groups(tenant_id,farm_id,id)
);

CREATE TABLE core_memberships (
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    animal_id TEXT NOT NULL,
    animal_version BIGINT NOT NULL,
    group_id TEXT,
    effective_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id,farm_id,animal_id,animal_version),
    FOREIGN KEY (tenant_id,farm_id,animal_id) REFERENCES animals(tenant_id,farm_id,id),
    FOREIGN KEY (tenant_id,farm_id,group_id) REFERENCES core_groups(tenant_id,farm_id,id)
);

CREATE TABLE core_identifiers (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    animal_id TEXT NOT NULL,
    animal_version BIGINT NOT NULL,
    old_tag TEXT,
    new_tag TEXT,
    reason TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    UNIQUE (tenant_id,farm_id,animal_id,animal_version),
    FOREIGN KEY (tenant_id,farm_id,animal_id) REFERENCES animals(tenant_id,farm_id,id)
);

CREATE TRIGGER core_facts_no_update BEFORE UPDATE ON core_facts FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER core_facts_no_delete BEFORE DELETE ON core_facts FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER core_group_states_no_update BEFORE UPDATE ON core_group_states FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER core_group_states_no_delete BEFORE DELETE ON core_group_states FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER core_memberships_no_update BEFORE UPDATE ON core_memberships FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER core_memberships_no_delete BEFORE DELETE ON core_memberships FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER core_identifiers_no_update BEFORE UPDATE ON core_identifiers FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER core_identifiers_no_delete BEFORE DELETE ON core_identifiers FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER core_groups_no_update BEFORE UPDATE ON core_groups FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER core_groups_no_delete BEFORE DELETE ON core_groups FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TABLE core_operation_ids (
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    PRIMARY KEY (tenant_id,farm_id,operation_id)
);

CREATE TABLE domain_outbox (
 event_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL,
 producer TEXT NOT NULL, source_sequence BIGINT NOT NULL,
 envelope_json TEXT NOT NULL, payload_hash TEXT NOT NULL,
 UNIQUE(tenant_id,farm_id,producer,source_sequence)
);

CREATE TABLE domain_delivery (
 event_id TEXT PRIMARY KEY REFERENCES domain_outbox(event_id),
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, attempts BIGINT NOT NULL DEFAULT 0,
 acknowledged_at TEXT, last_failure TEXT, receipt TEXT
);

CREATE TRIGGER immutable_domain_outbox_update BEFORE UPDATE ON domain_outbox FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_domain_outbox_delete BEFORE DELETE ON domain_outbox FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

INSERT INTO herd_meta VALUES ('schema_version','2');

ALTER TABLE domain_outbox ADD UNIQUE(tenant_id,farm_id,event_id);

ALTER TABLE domain_delivery ADD FOREIGN KEY(tenant_id,farm_id,event_id) REFERENCES domain_outbox(tenant_id,farm_id,event_id);

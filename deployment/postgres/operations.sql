-- Declared service schema SHA256 8cec0dfe9c1a35d2fffe592e6b5f0ec22ec9c1a34a9c7964c2a0c2c1b45bca9b

CREATE TABLE operations_schema (version BIGINT PRIMARY KEY);

CREATE TABLE feed_lots (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    name TEXT NOT NULL,
    opening_quantity_mg BIGINT NOT NULL CHECK(opening_quantity_mg > 0),
    remaining_quantity_mg BIGINT NOT NULL CHECK(remaining_quantity_mg >= 0
        AND remaining_quantity_mg <= opening_quantity_mg),
    total_cost_minor BIGINT NOT NULL CHECK(total_cost_minor >= 0),
    remaining_cost_minor BIGINT NOT NULL CHECK(remaining_cost_minor >= 0
        AND remaining_cost_minor <= total_cost_minor),
    currency TEXT NOT NULL,
    received_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    version BIGINT NOT NULL CHECK(version > 0),
    original_quantity TEXT NOT NULL,
    original_unit TEXT NOT NULL,
    original_total_cost TEXT NOT NULL
);

CREATE INDEX feed_lots_scope ON feed_lots(tenant_id, farm_id);

CREATE TABLE feed_issues (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    lot_id TEXT NOT NULL REFERENCES feed_lots(id),
    animal_id TEXT NOT NULL,
    quantity_mg BIGINT NOT NULL CHECK(quantity_mg > 0),
    cost_minor BIGINT NOT NULL CHECK(cost_minor >= 0),
    currency TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('active', 'voided')),
    version BIGINT NOT NULL CHECK(version > 0),
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    note TEXT,
    original_quantity TEXT NOT NULL,
    original_unit TEXT NOT NULL,
    voided_at TEXT,
    voided_by TEXT,
    void_reason TEXT,
    CHECK((state = 'active' AND voided_at IS NULL AND voided_by IS NULL
           AND void_reason IS NULL) OR
          (state = 'voided' AND voided_at IS NOT NULL AND voided_by IS NOT NULL
           AND void_reason IS NOT NULL))
);

CREATE INDEX feed_issues_scope ON feed_issues(tenant_id, farm_id);

CREATE INDEX feed_issues_lot ON feed_issues(lot_id, state);

CREATE TABLE idempotency (
    actor_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    request_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY(actor_id, tenant_id, farm_id, endpoint, request_key)
);

CREATE TABLE audit_events (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX audit_scope ON audit_events(tenant_id, farm_id);

CREATE TABLE outbox (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE REFERENCES audit_events(id),
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    published_at TEXT
);

CREATE TRIGGER immutable_audit_update BEFORE UPDATE ON audit_events FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_audit_delete BEFORE DELETE ON audit_events FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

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

CREATE TABLE supply_event_links (
 legacy_event_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL,
 event_id TEXT NOT NULL UNIQUE REFERENCES domain_outbox(event_id)
);

CREATE TABLE ration_versions (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT NOT NULL, version BIGINT NOT NULL,
 record_json TEXT NOT NULL, PRIMARY KEY(tenant_id,farm_id,id,version)
);

CREATE TABLE feedings (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, record_json TEXT NOT NULL
);

CREATE TABLE supply_movements (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, lot_id TEXT NOT NULL,
 issue_id TEXT, movement_id TEXT, kind TEXT NOT NULL, quantity_delta_mg BIGINT NOT NULL,
 cost_delta_minor BIGINT NOT NULL, currency TEXT NOT NULL, record_json TEXT NOT NULL
);

CREATE INDEX supply_movements_lot ON supply_movements(tenant_id,farm_id,lot_id);

CREATE TRIGGER immutable_ration_versions_update BEFORE UPDATE ON ration_versions FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_ration_versions_delete BEFORE DELETE ON ration_versions FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_feedings_update BEFORE UPDATE ON feedings FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_feedings_delete BEFORE DELETE ON feedings FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_supply_movements_update BEFORE UPDATE ON supply_movements FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_supply_movements_delete BEFORE DELETE ON supply_movements FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TABLE material_lots (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, version BIGINT NOT NULL,
 record_json TEXT NOT NULL
);

CREATE TABLE material_balances (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, lot_id TEXT NOT NULL REFERENCES material_lots(id),
 location TEXT NOT NULL, quantity_micro BIGINT NOT NULL CHECK(quantity_micro>=0),
 cost_minor BIGINT NOT NULL CHECK(cost_minor>=0), PRIMARY KEY(tenant_id,farm_id,lot_id,location)
);

CREATE TABLE material_movements (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, lot_id TEXT NOT NULL REFERENCES material_lots(id),
 recorded_at TEXT NOT NULL, record_json TEXT NOT NULL
);

CREATE TABLE material_reconciliations (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, lot_id TEXT NOT NULL REFERENCES material_lots(id),
 administration_id TEXT NOT NULL, movement_id TEXT REFERENCES material_movements(id), record_json TEXT NOT NULL,
 UNIQUE(tenant_id,farm_id,administration_id)
);

CREATE TRIGGER immutable_material_movements_update BEFORE UPDATE ON material_movements FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_material_movements_delete BEFORE DELETE ON material_movements FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

INSERT INTO operations_schema VALUES (1);

ALTER TABLE domain_outbox ADD UNIQUE(tenant_id,farm_id,event_id);

ALTER TABLE domain_delivery ADD FOREIGN KEY(tenant_id,farm_id,event_id) REFERENCES domain_outbox(tenant_id,farm_id,event_id);

ALTER TABLE feed_lots ADD UNIQUE(tenant_id,farm_id,id);

ALTER TABLE feed_issues ADD FOREIGN KEY(tenant_id,farm_id,lot_id) REFERENCES feed_lots(tenant_id,farm_id,id);

ALTER TABLE audit_events ADD UNIQUE(tenant_id,farm_id,id);

ALTER TABLE outbox ADD FOREIGN KEY(tenant_id,farm_id,event_id) REFERENCES audit_events(tenant_id,farm_id,id);

ALTER TABLE supply_event_links ADD FOREIGN KEY(tenant_id,farm_id,event_id) REFERENCES domain_outbox(tenant_id,farm_id,event_id);

ALTER TABLE material_lots ADD UNIQUE(tenant_id,farm_id,id);

ALTER TABLE material_movements ADD UNIQUE(tenant_id,farm_id,id);

ALTER TABLE material_balances ADD FOREIGN KEY(tenant_id,farm_id,lot_id) REFERENCES material_lots(tenant_id,farm_id,id);

ALTER TABLE material_movements ADD FOREIGN KEY(tenant_id,farm_id,lot_id) REFERENCES material_lots(tenant_id,farm_id,id);

ALTER TABLE material_reconciliations ADD FOREIGN KEY(tenant_id,farm_id,lot_id) REFERENCES material_lots(tenant_id,farm_id,id);

ALTER TABLE material_reconciliations ADD FOREIGN KEY(tenant_id,farm_id,movement_id) REFERENCES material_movements(tenant_id,farm_id,id);

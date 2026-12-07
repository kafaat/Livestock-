-- Declared service schema SHA256 587319b4f2b5c1712df6ccfb577c0ee4328f539c8d4876f66cc917b9e31112f6

CREATE TABLE economics_schema(version BIGINT PRIMARY KEY);

CREATE TABLE economic_receipts (
 event_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, producer TEXT NOT NULL,
 source_sequence BIGINT NOT NULL, payload_hash TEXT NOT NULL, envelope_json TEXT NOT NULL,
 receipt TEXT NOT NULL, accepted_at TEXT NOT NULL, recorded_at TEXT NOT NULL, projected_json TEXT NOT NULL,
 UNIQUE(tenant_id,farm_id,producer,source_sequence)
);

CREATE TABLE financial_history (
 id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, kind TEXT NOT NULL,
 invoice_id TEXT, reverses_id TEXT UNIQUE, record_json TEXT NOT NULL, recorded_at TEXT NOT NULL
);

CREATE INDEX financial_scope ON financial_history(tenant_id,farm_id,invoice_id);

CREATE TABLE financial_requests (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, actor_id TEXT NOT NULL, endpoint TEXT NOT NULL,
 operation_id TEXT NOT NULL, request_hash TEXT NOT NULL, record_id TEXT NOT NULL REFERENCES financial_history(id),
 PRIMARY KEY(tenant_id,farm_id,actor_id,endpoint,operation_id)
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

CREATE TRIGGER immutable_economic_receipts_update BEFORE UPDATE ON economic_receipts FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_economic_receipts_delete BEFORE DELETE ON economic_receipts FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_financial_history_update BEFORE UPDATE ON financial_history FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_financial_history_delete BEFORE DELETE ON financial_history FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_financial_requests_update BEFORE UPDATE ON financial_requests FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_financial_requests_delete BEFORE DELETE ON financial_requests FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TABLE allocation_policies (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT NOT NULL, version BIGINT NOT NULL,
 record_json TEXT NOT NULL, PRIMARY KEY(tenant_id,farm_id,id,version)
);

CREATE TABLE cost_allocations (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, record_json TEXT NOT NULL
);

CREATE TABLE allocation_sources (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, event_id TEXT NOT NULL REFERENCES economic_receipts(event_id),
 allocation_id TEXT NOT NULL REFERENCES cost_allocations(id), PRIMARY KEY(tenant_id,farm_id,event_id)
);

CREATE TABLE allocation_requests (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, actor_id TEXT NOT NULL, endpoint TEXT NOT NULL,
 operation_id TEXT NOT NULL, request_hash TEXT NOT NULL, response_json TEXT NOT NULL,
 PRIMARY KEY(tenant_id,farm_id,actor_id,endpoint,operation_id)
);

CREATE TRIGGER immutable_allocation_policies_update BEFORE UPDATE ON allocation_policies FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_allocation_policies_delete BEFORE DELETE ON allocation_policies FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_cost_allocations_update BEFORE UPDATE ON cost_allocations FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_cost_allocations_delete BEFORE DELETE ON cost_allocations FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_allocation_sources_update BEFORE UPDATE ON allocation_sources FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_allocation_sources_delete BEFORE DELETE ON allocation_sources FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_allocation_requests_update BEFORE UPDATE ON allocation_requests FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER immutable_allocation_requests_delete BEFORE DELETE ON allocation_requests FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

INSERT INTO economics_schema VALUES (1);

ALTER TABLE domain_outbox ADD UNIQUE(tenant_id,farm_id,event_id);

ALTER TABLE domain_delivery ADD FOREIGN KEY(tenant_id,farm_id,event_id) REFERENCES domain_outbox(tenant_id,farm_id,event_id);

ALTER TABLE financial_history ADD UNIQUE(tenant_id,farm_id,id);

ALTER TABLE financial_requests ADD FOREIGN KEY(tenant_id,farm_id,record_id) REFERENCES financial_history(tenant_id,farm_id,id);

ALTER TABLE economic_receipts ADD UNIQUE(tenant_id,farm_id,event_id);

ALTER TABLE allocation_sources ADD FOREIGN KEY(tenant_id,farm_id,event_id) REFERENCES economic_receipts(tenant_id,farm_id,event_id);

ALTER TABLE cost_allocations ADD UNIQUE(tenant_id,farm_id,id);

ALTER TABLE allocation_sources ADD FOREIGN KEY(tenant_id,farm_id,allocation_id) REFERENCES cost_allocations(tenant_id,farm_id,id);

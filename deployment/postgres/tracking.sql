-- Declared service schema SHA256 f643d17ade81e0d6c1be7f1b7ad16294694ba34bd0afa07fed56318c7a4f8ad5

CREATE TABLE tracking_meta(version BIGINT PRIMARY KEY CHECK(version=1));

CREATE TABLE tracking_devices(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,
 external_id TEXT NOT NULL,body_json TEXT NOT NULL,version BIGINT NOT NULL CHECK(version>=1),
 UNIQUE(tenant_id,farm_id,external_id),UNIQUE(tenant_id,farm_id,id)
);

CREATE TABLE tracking_assignments(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,
 device_id TEXT NOT NULL,animal_id TEXT NOT NULL,effective_from TEXT NOT NULL,effective_to TEXT,
 body_json TEXT NOT NULL,UNIQUE(tenant_id,farm_id,id),
 FOREIGN KEY(tenant_id,farm_id,device_id) REFERENCES tracking_devices(tenant_id,farm_id,id)
);

CREATE INDEX tracking_assignment_time ON tracking_assignments(tenant_id,farm_id,device_id,effective_from);

CREATE UNIQUE INDEX tracking_one_open_assignment ON tracking_assignments(tenant_id,farm_id,device_id) WHERE effective_to IS NULL;

CREATE TABLE tracking_measurements(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,device_id TEXT NOT NULL,
 provider_event_id TEXT NOT NULL,request_hash TEXT NOT NULL,animal_id TEXT,assignment_id TEXT,
 observed_at TEXT NOT NULL,received_at TEXT NOT NULL,kind TEXT NOT NULL,body_json TEXT NOT NULL,
 UNIQUE(tenant_id,farm_id,device_id,provider_event_id),
 FOREIGN KEY(tenant_id,farm_id,device_id) REFERENCES tracking_devices(tenant_id,farm_id,id),
 FOREIGN KEY(tenant_id,farm_id,assignment_id) REFERENCES tracking_assignments(tenant_id,farm_id,id)
);

CREATE INDEX tracking_measurement_time ON tracking_measurements(tenant_id,farm_id,animal_id,observed_at);

CREATE TABLE tracking_alerts(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,animal_id TEXT NOT NULL,
 version BIGINT NOT NULL CHECK(version>=1),body_json TEXT NOT NULL
);

CREATE TABLE tracking_reviews(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,alert_id TEXT NOT NULL,
 body_json TEXT NOT NULL
);

CREATE TABLE tracking_operations(
 tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,actor_id TEXT NOT NULL,endpoint TEXT NOT NULL,
 key TEXT NOT NULL,request_hash TEXT NOT NULL,response_json TEXT NOT NULL,
 PRIMARY KEY(tenant_id,farm_id,actor_id,endpoint,key)
);

CREATE TRIGGER tracking_measurement_no_update BEFORE UPDATE ON tracking_measurements FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER tracking_measurement_no_delete BEFORE DELETE ON tracking_measurements FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER tracking_review_no_update BEFORE UPDATE ON tracking_reviews FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

CREATE TRIGGER tracking_review_no_delete BEFORE DELETE ON tracking_reviews FOR EACH ROW EXECUTE FUNCTION livestock_immutable();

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

INSERT INTO tracking_meta VALUES (1);

ALTER TABLE domain_outbox ADD UNIQUE(tenant_id,farm_id,event_id);

ALTER TABLE domain_delivery ADD FOREIGN KEY(tenant_id,farm_id,event_id) REFERENCES domain_outbox(tenant_id,farm_id,event_id);

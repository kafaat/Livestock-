CREATE TABLE IF NOT EXISTS tracking_meta(version INTEGER PRIMARY KEY CHECK(version=1));
INSERT OR IGNORE INTO tracking_meta VALUES(1);
CREATE TABLE IF NOT EXISTS tracking_devices(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,
 external_id TEXT NOT NULL,body_json TEXT NOT NULL,version INTEGER NOT NULL CHECK(version>=1),
 UNIQUE(tenant_id,farm_id,external_id),UNIQUE(tenant_id,farm_id,id)
);
CREATE TABLE IF NOT EXISTS tracking_assignments(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,
 device_id TEXT NOT NULL,animal_id TEXT NOT NULL,effective_from TEXT NOT NULL,effective_to TEXT,
 body_json TEXT NOT NULL,UNIQUE(tenant_id,farm_id,id),
 FOREIGN KEY(tenant_id,farm_id,device_id) REFERENCES tracking_devices(tenant_id,farm_id,id)
);
CREATE INDEX IF NOT EXISTS tracking_assignment_time ON tracking_assignments(tenant_id,farm_id,device_id,effective_from);
CREATE UNIQUE INDEX IF NOT EXISTS tracking_one_open_assignment ON tracking_assignments(tenant_id,farm_id,device_id) WHERE effective_to IS NULL;
CREATE TABLE IF NOT EXISTS tracking_measurements(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,device_id TEXT NOT NULL,
 provider_event_id TEXT NOT NULL,request_hash TEXT NOT NULL,animal_id TEXT,assignment_id TEXT,
 observed_at TEXT NOT NULL,received_at TEXT NOT NULL,kind TEXT NOT NULL,body_json TEXT NOT NULL,
 UNIQUE(tenant_id,farm_id,device_id,provider_event_id),
 FOREIGN KEY(tenant_id,farm_id,device_id) REFERENCES tracking_devices(tenant_id,farm_id,id),
 FOREIGN KEY(tenant_id,farm_id,assignment_id) REFERENCES tracking_assignments(tenant_id,farm_id,id)
);
CREATE INDEX IF NOT EXISTS tracking_measurement_time ON tracking_measurements(tenant_id,farm_id,animal_id,observed_at);
CREATE TABLE IF NOT EXISTS tracking_alerts(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,animal_id TEXT NOT NULL,
 version INTEGER NOT NULL CHECK(version>=1),body_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tracking_reviews(
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,alert_id TEXT NOT NULL,
 body_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tracking_operations(
 tenant_id TEXT NOT NULL,farm_id TEXT NOT NULL,actor_id TEXT NOT NULL,endpoint TEXT NOT NULL,
 key TEXT NOT NULL,request_hash TEXT NOT NULL,response_json TEXT NOT NULL,
 PRIMARY KEY(tenant_id,farm_id,actor_id,endpoint,key)
);
CREATE TRIGGER IF NOT EXISTS tracking_measurement_no_update BEFORE UPDATE ON tracking_measurements BEGIN SELECT RAISE(ABORT,'measurements are immutable'); END;
CREATE TRIGGER IF NOT EXISTS tracking_measurement_no_delete BEFORE DELETE ON tracking_measurements BEGIN SELECT RAISE(ABORT,'measurements are immutable'); END;
CREATE TRIGGER IF NOT EXISTS tracking_review_no_update BEFORE UPDATE ON tracking_reviews BEGIN SELECT RAISE(ABORT,'reviews are immutable'); END;
CREATE TRIGGER IF NOT EXISTS tracking_review_no_delete BEFORE DELETE ON tracking_reviews BEGIN SELECT RAISE(ABORT,'reviews are immutable'); END;

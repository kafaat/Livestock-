CREATE TABLE IF NOT EXISTS access_schema(version INTEGER PRIMARY KEY CHECK(version=1));
INSERT OR IGNORE INTO access_schema(version) VALUES(1);
CREATE TABLE IF NOT EXISTS tenants(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS farms(id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), name TEXT NOT NULL, UNIQUE(tenant_id,id));
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), username TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL, password_hash TEXT NOT NULL, disabled INTEGER NOT NULL DEFAULT 0 CHECK(disabled IN(0,1)), UNIQUE(tenant_id,id));
CREATE TABLE IF NOT EXISTS memberships(tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, user_id TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN('owner','manager','operator','viewer')), active INTEGER NOT NULL DEFAULT 1 CHECK(active IN(0,1)), PRIMARY KEY(farm_id,user_id), FOREIGN KEY(tenant_id,farm_id) REFERENCES farms(tenant_id,id), FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id));
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), csrf_token TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN(0,1)));
CREATE INDEX IF NOT EXISTS sessions_by_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS login_attempts(username_hash TEXT PRIMARY KEY, window_start INTEGER NOT NULL, failed_count INTEGER NOT NULL CHECK(failed_count>=0));

CREATE TABLE IF NOT EXISTS role_profiles (
    tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, user_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN('veterinarian','nutritionist','storekeeper','accountant','collaborator')),
    PRIMARY KEY(farm_id,user_id),
    FOREIGN KEY(tenant_id,farm_id) REFERENCES farms(tenant_id,id),
    FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id)
);
CREATE TABLE IF NOT EXISTS oidc_links (
    issuer TEXT NOT NULL, subject TEXT NOT NULL, tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL, linked_at TEXT NOT NULL,
    PRIMARY KEY(issuer,subject),
    FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id)
);
CREATE TABLE IF NOT EXISTS oidc_attempts (
    state_hash TEXT PRIMARY KEY, binding_hash TEXT NOT NULL,
    nonce TEXT NOT NULL, verifier TEXT NOT NULL, expires_at INTEGER NOT NULL,
    used INTEGER NOT NULL DEFAULT 0 CHECK(used IN(0,1))
);

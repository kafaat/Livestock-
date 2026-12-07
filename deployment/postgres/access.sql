-- Declared service schema SHA256 6972ba14ed70381f2cb036cfaefe3232e589e250695fd8a1459cf1312473bbab

CREATE TABLE access_schema(version BIGINT PRIMARY KEY CHECK(version=1));

CREATE TABLE tenants(id TEXT PRIMARY KEY, name TEXT NOT NULL);

CREATE TABLE farms(id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), name TEXT NOT NULL, UNIQUE(tenant_id,id));

CREATE TABLE users(id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), username TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL, password_hash TEXT NOT NULL, disabled BIGINT NOT NULL DEFAULT 0 CHECK(disabled IN(0,1)), UNIQUE(tenant_id,id));

CREATE TABLE memberships(tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, user_id TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN('owner','manager','operator','viewer')), active BIGINT NOT NULL DEFAULT 1 CHECK(active IN(0,1)), PRIMARY KEY(farm_id,user_id), FOREIGN KEY(tenant_id,farm_id) REFERENCES farms(tenant_id,id), FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id));

CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), csrf_token TEXT NOT NULL, created_at BIGINT NOT NULL, expires_at BIGINT NOT NULL, revoked BIGINT NOT NULL DEFAULT 0 CHECK(revoked IN(0,1)));

CREATE INDEX sessions_by_user ON sessions(user_id);

CREATE TABLE login_attempts(username_hash TEXT PRIMARY KEY, window_start BIGINT NOT NULL, failed_count BIGINT NOT NULL CHECK(failed_count>=0));

CREATE TABLE role_profiles (
    tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, user_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN('veterinarian','nutritionist','storekeeper','accountant','collaborator')),
    PRIMARY KEY(farm_id,user_id),
    FOREIGN KEY(tenant_id,farm_id) REFERENCES farms(tenant_id,id),
    FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id)
);

CREATE TABLE oidc_links (
    issuer TEXT NOT NULL, subject TEXT NOT NULL, tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL, linked_at TEXT NOT NULL,
    PRIMARY KEY(issuer,subject),
    FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id)
);

CREATE TABLE oidc_attempts (
    state_hash TEXT PRIMARY KEY, binding_hash TEXT NOT NULL,
    nonce TEXT NOT NULL, verifier TEXT NOT NULL, expires_at BIGINT NOT NULL,
    used BIGINT NOT NULL DEFAULT 0 CHECK(used IN(0,1))
);

INSERT INTO access_schema VALUES (1);

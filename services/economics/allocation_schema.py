SCHEMA = """
CREATE TABLE IF NOT EXISTS allocation_policies (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
 record_json TEXT NOT NULL, PRIMARY KEY(tenant_id,farm_id,id,version)
);
CREATE TABLE IF NOT EXISTS cost_allocations (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, record_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS allocation_sources (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, event_id TEXT NOT NULL REFERENCES economic_receipts(event_id),
 allocation_id TEXT NOT NULL REFERENCES cost_allocations(id), PRIMARY KEY(tenant_id,farm_id,event_id)
);
CREATE TABLE IF NOT EXISTS allocation_requests (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, actor_id TEXT NOT NULL, endpoint TEXT NOT NULL,
 operation_id TEXT NOT NULL, request_hash TEXT NOT NULL, response_json TEXT NOT NULL,
 PRIMARY KEY(tenant_id,farm_id,actor_id,endpoint,operation_id)
);
"""
for table in ("allocation_policies","cost_allocations","allocation_sources","allocation_requests"):
    for operation in ("UPDATE","DELETE"):
        SCHEMA += f"""
CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation.lower()}
BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT, 'allocation facts are immutable'); END;
"""

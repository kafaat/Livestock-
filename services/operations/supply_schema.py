"""Supply v6 additive schema used by service startup and explicit migrations."""
SUPPLY_SCHEMA = """
CREATE TABLE IF NOT EXISTS ration_versions (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
 record_json TEXT NOT NULL, PRIMARY KEY(tenant_id,farm_id,id,version)
);
CREATE TABLE IF NOT EXISTS feedings (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, record_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS supply_movements (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, lot_id TEXT NOT NULL,
 issue_id TEXT, movement_id TEXT, kind TEXT NOT NULL, quantity_delta_mg INTEGER NOT NULL,
 cost_delta_minor INTEGER NOT NULL, currency TEXT NOT NULL, record_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS supply_movements_lot ON supply_movements(tenant_id,farm_id,lot_id);
"""
for table in ("ration_versions","feedings","supply_movements"):
    for operation in ("UPDATE","DELETE"):
        SUPPLY_SCHEMA += f"""
CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation.lower()}
BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT, 'supply facts are immutable'); END;
"""

SUPPLY_SCHEMA += """
CREATE TABLE IF NOT EXISTS material_lots (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, version INTEGER NOT NULL,
 record_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS material_balances (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, lot_id TEXT NOT NULL REFERENCES material_lots(id),
 location TEXT NOT NULL, quantity_micro INTEGER NOT NULL CHECK(quantity_micro>=0),
 cost_minor INTEGER NOT NULL CHECK(cost_minor>=0), PRIMARY KEY(tenant_id,farm_id,lot_id,location)
);
CREATE TABLE IF NOT EXISTS material_movements (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, lot_id TEXT NOT NULL REFERENCES material_lots(id),
 recorded_at TEXT NOT NULL, record_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS material_reconciliations (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, id TEXT PRIMARY KEY, lot_id TEXT NOT NULL REFERENCES material_lots(id),
 administration_id TEXT NOT NULL, movement_id TEXT REFERENCES material_movements(id), record_json TEXT NOT NULL,
 UNIQUE(tenant_id,farm_id,administration_id)
);
CREATE TRIGGER IF NOT EXISTS immutable_material_movements_update
BEFORE UPDATE ON material_movements BEGIN SELECT RAISE(ABORT, 'material movements are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_material_movements_delete
BEFORE DELETE ON material_movements BEGIN SELECT RAISE(ABORT, 'material movements are immutable'); END;
"""

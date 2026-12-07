"""Standalone local feed stock and expense service.

Quantities are integer milligrams. Supported currencies use two-decimal minor
units and remain separate. An issue records a stock issue,
not an observation of feed consumption. No cross-service SQL is performed.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import re
import sqlite3
from typing import Callable, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.responses import JSONResponse

from common.api import DomainError, bearer_token, install_errors, require_key
from common.auth import AccessClient, Principal
from common.clients import HerdClient
from common.db import Database, canonical_json, fingerprint, now_utc


MAX_INTEGER = 2**63 - 1
DECIMAL = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
OFFSET_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
    r"(?:Z|[+-](?:0[0-9]|1[0-9]|2[0-3]):[0-5][0-9])\Z"
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS operations_schema (version INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO operations_schema(version) VALUES (1);
CREATE TABLE IF NOT EXISTS feed_lots (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    name TEXT NOT NULL,
    opening_quantity_mg INTEGER NOT NULL CHECK(opening_quantity_mg > 0),
    remaining_quantity_mg INTEGER NOT NULL CHECK(remaining_quantity_mg >= 0
        AND remaining_quantity_mg <= opening_quantity_mg),
    total_cost_minor INTEGER NOT NULL CHECK(total_cost_minor >= 0),
    remaining_cost_minor INTEGER NOT NULL CHECK(remaining_cost_minor >= 0
        AND remaining_cost_minor <= total_cost_minor),
    currency TEXT NOT NULL,
    received_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version > 0),
    original_quantity TEXT NOT NULL,
    original_unit TEXT NOT NULL,
    original_total_cost TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS feed_lots_scope ON feed_lots(tenant_id, farm_id);
CREATE TABLE IF NOT EXISTS feed_issues (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    lot_id TEXT NOT NULL REFERENCES feed_lots(id),
    animal_id TEXT NOT NULL,
    quantity_mg INTEGER NOT NULL CHECK(quantity_mg > 0),
    cost_minor INTEGER NOT NULL CHECK(cost_minor >= 0),
    currency TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('active', 'voided')),
    version INTEGER NOT NULL CHECK(version > 0),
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
CREATE INDEX IF NOT EXISTS feed_issues_scope ON feed_issues(tenant_id, farm_id);
CREATE INDEX IF NOT EXISTS feed_issues_lot ON feed_issues(lot_id, state);
CREATE TABLE IF NOT EXISTS idempotency (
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
CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    farm_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_scope ON audit_events(tenant_id, farm_id);
CREATE TABLE IF NOT EXISTS outbox (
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
CREATE TRIGGER IF NOT EXISTS immutable_audit_update
BEFORE UPDATE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit facts are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_audit_delete
BEFORE DELETE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit facts are immutable'); END;
"""


def scaled_decimal(value: str, places: int, *, positive: bool) -> int:
    """Parse without float/Decimal context rounding; reject inexact precision."""
    if not isinstance(value, str) or len(value) > 80 or not DECIMAL.fullmatch(value):
        raise ValueError("Use a plain nonnegative decimal string, without an exponent.")
    whole, _, fraction = value.partition(".")
    if len(fraction) > places:
        raise ValueError(f"At most {places} decimal places are supported for this unit.")
    number = int(whole) * (10**places) + int(fraction.ljust(places, "0") or "0")
    if number > MAX_INTEGER or (positive and number == 0):
        raise ValueError("The amount must be positive and within the supported range." if positive
                         else "The amount exceeds the supported range.")
    return number


def quantity_mg(quantity: str, unit: str) -> int:
    return scaled_decimal(quantity, 6 if unit == "kg" else 3, positive=True)


def quantity_text(value: int) -> str:
    whole, fraction = divmod(value, 1_000_000)
    return f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")


def money_text(value: int) -> str:
    whole, fraction = divmod(value, 100)
    return f"{whole}.{fraction:02d}"


def parse_time(value: str) -> datetime:
    if not isinstance(value, str) or not OFFSET_TIME.fullmatch(value):
        raise ValueError("Use an ISO8601 timestamp with an explicit Z or ±HH:MM offset.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        # Also validate UTC representability at datetime's extreme year boundaries.
        parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError("The offset timestamp is outside the supported date range.") from exc
    return parsed


def valid_uuid(value: str) -> str:
    if str(UUID(value)) != value:
        raise ValueError("Use a canonical UUID identifier.")
    return value


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class FeedLotInput(InputModel):
    name: str = Field(min_length=1, max_length=200)
    quantity: str = Field(min_length=1, max_length=80)
    unit: Literal["kg", "g"]
    total_cost: str = Field(min_length=1, max_length=80)
    currency: Literal["SAR", "YER", "USD", "EUR", "AED", "QAR"]
    received_at: str

    @field_validator("name")
    @classmethod
    def name_present(cls, value):
        if not value.strip():
            raise ValueError("A feed lot name is required.")
        return value

    @field_validator("received_at")
    @classmethod
    def valid_time(cls, value):
        parse_time(value)
        return value

    @model_validator(mode="after")
    def exact_amounts(self):
        quantity_mg(self.quantity, self.unit)
        scaled_decimal(self.total_cost, 2, positive=False)
        return self


class FeedIssueInput(InputModel):
    lot_id: str = Field(min_length=36, max_length=36)
    animal_id: str = Field(min_length=36, max_length=36)
    quantity: str = Field(min_length=1, max_length=80)
    unit: Literal["kg", "g"]
    occurred_at: str
    note: str | None = Field(max_length=2000)

    @field_validator("lot_id", "animal_id")
    @classmethod
    def valid_identifier(cls, value):
        return valid_uuid(value)

    @field_validator("occurred_at")
    @classmethod
    def valid_time(cls, value):
        parse_time(value)
        return value

    @model_validator(mode="after")
    def exact_amounts(self):
        quantity_mg(self.quantity, self.unit)
        return self


class VoidInput(InputModel):
    expected_version: int = Field(ge=1, le=MAX_INTEGER)
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def reason_present(cls, value):
        if not value.strip():
            raise ValueError("A reason is required to void an issue.")
        return value


def lot_result(row) -> dict:
    return {
        "id": row["id"], "farm_id": row["farm_id"], "name": row["name"],
        "opening_quantity_kg": quantity_text(row["opening_quantity_mg"]),
        "remaining_quantity_kg": quantity_text(row["remaining_quantity_mg"]),
        "total_cost": money_text(row["total_cost_minor"]),
        "remaining_cost": money_text(row["remaining_cost_minor"]),
        "currency": row["currency"], "received_at": row["received_at"],
        "recorded_at": row["recorded_at"], "recorded_by": row["recorded_by"],
        "version": row["version"],
        "original_quantity": row["original_quantity"], "original_unit": row["original_unit"],
        "original_total_cost": row["original_total_cost"],
    }


def issue_result(row) -> dict:
    return {
        "id": row["id"], "farm_id": row["farm_id"], "animal_id": row["animal_id"],
        "lot_id": row["lot_id"], "quantity_kg": quantity_text(row["quantity_mg"]),
        "cost": money_text(row["cost_minor"]), "currency": row["currency"],
        "state": row["state"], "version": row["version"],
        "occurred_at": row["occurred_at"], "recorded_at": row["recorded_at"],
        "recorded_by": row["recorded_by"], "note": row["note"],
        "voided_at": row["voided_at"], "voided_by": row["voided_by"],
        "void_reason": row["void_reason"],
        "original_quantity": row["original_quantity"], "original_unit": row["original_unit"],
    }


def replay(con, principal, endpoint, key, request_hash):
    row = con.execute(
        "SELECT request_hash,response_json FROM idempotency WHERE "
        "actor_id=? AND tenant_id=? AND farm_id=? AND endpoint=? AND request_key=?",
        (principal.actor_id, principal.tenant_id, principal.farm_id, endpoint, key),
    ).fetchone()
    if row is None:
        return None
    if row["request_hash"] != request_hash:
        raise DomainError(409, "IDEMPOTENCY_CONFLICT", "معرف العملية مستخدم بمحتوى مختلف.")
    return json.loads(row["response_json"])


def save_result(con, principal, endpoint, key, request_hash, result, recorded_at):
    con.execute(
        "INSERT INTO idempotency "
        "(actor_id,tenant_id,farm_id,endpoint,request_key,request_hash,response_json,recorded_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (principal.actor_id, principal.tenant_id, principal.farm_id, endpoint, key,
         request_hash, canonical_json(result), recorded_at),
    )


def append_event(con, principal, event_type, entity_id, recorded_at, payload):
    event_id = str(uuid4())
    envelope = {
        "id": event_id, "type": event_type, "entity_id": entity_id,
        "tenant_id": principal.tenant_id, "farm_id": principal.farm_id,
        "actor_id": principal.actor_id, "recorded_at": recorded_at, "facts": payload,
    }
    serialized = canonical_json(envelope)
    con.execute(
        "INSERT INTO audit_events VALUES (?,?,?,?,?,?,?,?)",
        (event_id, principal.tenant_id, principal.farm_id, principal.actor_id,
         event_type, entity_id, recorded_at, serialized),
    )
    con.execute(
        "INSERT INTO outbox "
        "(id,event_id,tenant_id,farm_id,event_type,entity_id,payload_json,created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (str(uuid4()), event_id, principal.tenant_id, principal.farm_id,
         event_type, entity_id, serialized, recorded_at),
    )


def earliest_birth(animal: dict) -> date | None:
    """Use recorded birth facts; an unknown birth remains unknown."""
    try:
        birth = animal["birth"]
        if birth["mode"] == "unknown":
            return None
        if birth["mode"] == "known":
            return date.fromisoformat(birth["date"])
        if birth["mode"] == "estimated":
            low, high = birth["minimum_days"], birth["maximum_days"]
            if type(low) is not int or type(high) is not int or not 0 <= low <= high:
                raise ValueError("Invalid age range")
            return date.fromisoformat(birth["as_of"]) - timedelta(days=high)
        raise ValueError("Unknown birth mode")
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise DomainError(503, "HERD_PROTOCOL_ERROR", "تعذر قراءة بيانات ميلاد الحيوان.") from exc


def create_app(db_path, access_client: AccessClient, herd_client: HerdClient, *,
               clock: Callable | None = None, failure_hook: Callable[[str], None] | None = None) -> FastAPI:
    db = Database(db_path)
    db.initialize(SCHEMA)
    app = FastAPI(title="Livestock v5 Operations", version="5.0.0")
    install_errors(app)
    app.state.db = db

    def current_time():
        value = (clock or now_utc)()
        result = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
        if not isinstance(result, datetime) or result.tzinfo is None or result.utcoffset() is None:
            raise ValueError("The internal clock must return an offset-aware datetime.")
        return result.astimezone(timezone.utc)

    def fail(stage):
        if failure_hook is not None:
            failure_hook(stage)

    async def authorize(request, farm_id, permission):
        token = bearer_token(request)
        principal = await access_client.authorize(token, farm_id, permission)
        if principal.farm_id != farm_id:
            raise DomainError(503, "ACCESS_PROTOCOL_ERROR", "تعذر مطابقة نطاق المزرعة.")
        return token, principal

    def scope(principal: Principal):
        return (principal.tenant_id, principal.farm_id)

    @app.get("/health/live")
    async def live():
        return {"status": "ok", "service": "operations"}

    @app.get("/health/ready")
    async def ready():
        try:
            db.require_schema(SCHEMA)
            with closing(db.connect()) as con:
                versions = con.execute("SELECT version FROM operations_schema").fetchall()
                if [row["version"] for row in versions] != [1]:
                    raise sqlite3.DatabaseError("Unexpected operations schema version")
                for table in ("feed_lots", "feed_issues", "audit_events", "outbox", "idempotency"):
                    con.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
        except sqlite3.Error as exc:
            raise DomainError(503, "DATABASE_NOT_READY", "قاعدة بيانات التشغيل غير جاهزة.") from exc
        return {"status": "ready", "service": "operations", "schema_version": 1}

    @app.get("/v1/farms/{farm_id}/feed-lots")
    async def list_lots(farm_id: str, request: Request):
        _, principal = await authorize(request, farm_id, "operations.read")
        with closing(db.connect()) as con:
            rows = con.execute("SELECT * FROM feed_lots WHERE tenant_id=? AND farm_id=? "
                               "ORDER BY recorded_at,id", scope(principal)).fetchall()
        return {"items": [lot_result(row) for row in rows]}

    @app.post("/v1/farms/{farm_id}/feed-lots")
    async def create_lot(farm_id: str, body: FeedLotInput, request: Request):
        _, principal = await authorize(request, farm_id, "operations.write")
        key, endpoint = require_key(request), "feed-lots.create"
        payload = body.model_dump()
        request_hash = fingerprint(payload)
        with db.transaction() as con:
            previous = replay(con, principal, endpoint, key, request_hash)
            if previous is not None:
                return JSONResponse(previous, status_code=200)
            current = current_time()
            if parse_time(body.received_at) > current:
                raise DomainError(422, "FUTURE_RECEIPT", "وقت الاستلام لا يمكن أن يكون في المستقبل.")
            recorded_at, lot_id = current.isoformat(), str(uuid4())
            quantity = quantity_mg(body.quantity, body.unit)
            cost = scaled_decimal(body.total_cost, 2, positive=False)
            con.execute(
                "INSERT INTO feed_lots "
                "(id,tenant_id,farm_id,name,opening_quantity_mg,remaining_quantity_mg,"
                "total_cost_minor,remaining_cost_minor,currency,received_at,recorded_at,"
                "recorded_by,version,original_quantity,original_unit,original_total_cost) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)",
                (lot_id, *scope(principal), body.name, quantity, quantity, cost, cost,
                 body.currency, body.received_at, recorded_at, principal.actor_id,
                 body.quantity, body.unit, body.total_cost),
            )
            result = lot_result(con.execute("SELECT * FROM feed_lots WHERE id=? AND tenant_id=? AND farm_id=?",
                                            (lot_id, *scope(principal))).fetchone())
            append_event(con, principal, "feed_lot.received", lot_id, recorded_at,
                         {"input": payload, "receipt": result})
            save_result(con, principal, endpoint, key, request_hash, result, recorded_at)
            fail("feed_lot.before_commit")
        return JSONResponse(result, status_code=201)

    @app.get("/v1/farms/{farm_id}/feed-issues")
    async def list_issues(farm_id: str, request: Request):
        _, principal = await authorize(request, farm_id, "operations.read")
        with closing(db.connect()) as con:
            rows = con.execute("SELECT * FROM feed_issues WHERE tenant_id=? AND farm_id=? "
                               "ORDER BY recorded_at,id", scope(principal)).fetchall()
        return {"items": [issue_result(row) for row in rows]}

    @app.post("/v1/farms/{farm_id}/feed-issues")
    async def create_issue(farm_id: str, body: FeedIssueInput, request: Request):
        token, principal = await authorize(request, farm_id, "operations.write")
        key, endpoint = require_key(request), "feed-issues.create"
        payload = body.model_dump()
        request_hash = fingerprint(payload)
        # A completed request is replayed before the mutable animal/stock checks.
        # Recheck under the write lock to handle concurrent identical requests.
        with closing(db.connect()) as con:
            previous = replay(con, principal, endpoint, key, request_hash)
        if previous is not None:
            return JSONResponse(previous, status_code=200)
        animal = await herd_client.get_animal(token, principal.farm_id, body.animal_id)
        if not isinstance(animal, dict) or animal.get("id") != body.animal_id or animal.get("farm_id") != principal.farm_id:
            raise DomainError(503, "HERD_PROTOCOL_ERROR", "تعذر مطابقة هوية الحيوان.")
        with db.transaction() as con:
            previous = replay(con, principal, endpoint, key, request_hash)
            if previous is not None:
                return JSONResponse(previous, status_code=200)
            lot = con.execute("SELECT * FROM feed_lots WHERE id=? AND tenant_id=? AND farm_id=?",
                              (body.lot_id, *scope(principal))).fetchone()
            if lot is None:
                raise DomainError(404, "FEED_LOT_NOT_FOUND", "دفعة العلف غير موجودة في المزرعة الحالية.")
            occurred = parse_time(body.occurred_at)
            current = current_time()
            if occurred > current:
                raise DomainError(422, "FUTURE_ISSUE", "وقت الصرف لا يمكن أن يكون في المستقبل.")
            if occurred < parse_time(lot["received_at"]):
                raise DomainError(422, "ISSUE_BEFORE_RECEIPT", "وقت الصرف يسبق استلام دفعة العلف.")
            birth = earliest_birth(animal)
            if birth is not None and occurred.date() < birth:
                raise DomainError(422, "ISSUE_BEFORE_BIRTH", "وقت الصرف يسبق تاريخ ميلاد الحيوان الممكن.")
            quantity = quantity_mg(body.quantity, body.unit)
            remaining = lot["remaining_quantity_mg"]
            if quantity > remaining:
                raise DomainError(409, "INSUFFICIENT_STOCK", "كمية العلف المتاحة لا تكفي للصرف.")
            # Round half up using integer arithmetic, from the current residual
            # pool. The final issue takes the entire residual minor-unit cost.
            cost = ((2 * lot["remaining_cost_minor"] * quantity + remaining) // (2 * remaining))
            recorded_at, issue_id = current.isoformat(), str(uuid4())
            con.execute(
                "UPDATE feed_lots SET remaining_quantity_mg=remaining_quantity_mg-?, "
                "remaining_cost_minor=remaining_cost_minor-?,version=version+1 "
                "WHERE id=? AND tenant_id=? AND farm_id=?",
                (quantity, cost, body.lot_id, *scope(principal)),
            )
            con.execute(
                "INSERT INTO feed_issues "
                "(id,tenant_id,farm_id,lot_id,animal_id,quantity_mg,cost_minor,currency,"
                "state,version,occurred_at,recorded_at,recorded_by,note,original_quantity,original_unit) "
                "VALUES (?,?,?,?,?,?,?,?,'active',1,?,?,?,?,?,?)",
                (issue_id, *scope(principal), body.lot_id, body.animal_id, quantity, cost,
                 lot["currency"], body.occurred_at, recorded_at, principal.actor_id,
                 body.note, body.quantity, body.unit),
            )
            result = issue_result(con.execute("SELECT * FROM feed_issues WHERE id=? AND tenant_id=? AND farm_id=?",
                                              (issue_id, *scope(principal))).fetchone())
            append_event(con, principal, "feed_issue.recorded", issue_id, recorded_at,
                         {"input": payload, "issue": result})
            save_result(con, principal, endpoint, key, request_hash, result, recorded_at)
            fail("feed_issue.before_commit")
        return JSONResponse(result, status_code=201)

    @app.post("/v1/farms/{farm_id}/feed-issues/{issue_id}/void")
    async def void_issue(farm_id: str, issue_id: str, body: VoidInput, request: Request):
        _, principal = await authorize(request, farm_id, "operations.write")
        key, endpoint = require_key(request), f"feed-issues.{issue_id}.void"
        payload = body.model_dump()
        request_hash = fingerprint(payload)
        with db.transaction() as con:
            previous = replay(con, principal, endpoint, key, request_hash)
            if previous is not None:
                return JSONResponse(previous, status_code=200)
            issue = con.execute("SELECT * FROM feed_issues WHERE id=? AND tenant_id=? AND farm_id=?",
                                (issue_id, *scope(principal))).fetchone()
            if issue is None:
                raise DomainError(404, "FEED_ISSUE_NOT_FOUND", "صرف العلف غير موجود في المزرعة الحالية.")
            if issue["version"] != body.expected_version:
                raise DomainError(409, "VERSION_CONFLICT", "تغير إصدار الصرف؛ حدّث السجل قبل المتابعة.",
                                  {"current_version": issue["version"]})
            if issue["state"] != "active":
                raise DomainError(409, "ISSUE_ALREADY_VOIDED", "تم إلغاء الصرف سابقًا.")
            lot = con.execute("SELECT * FROM feed_lots WHERE id=? AND tenant_id=? AND farm_id=?",
                              (issue["lot_id"], *scope(principal))).fetchone()
            if lot is None:
                raise DomainError(409, "LOT_INTEGRITY_ERROR", "تعذر مطابقة دفعة العلف الأصلية.")
            recorded_at = current_time().isoformat()
            con.execute(
                "UPDATE feed_lots SET remaining_quantity_mg=remaining_quantity_mg+?, "
                "remaining_cost_minor=remaining_cost_minor+?,version=version+1 "
                "WHERE id=? AND tenant_id=? AND farm_id=?",
                (issue["quantity_mg"], issue["cost_minor"], issue["lot_id"], *scope(principal)),
            )
            con.execute(
                "UPDATE feed_issues SET state='voided',version=version+1,"
                "voided_at=?,voided_by=?,void_reason=? WHERE id=? AND tenant_id=? AND farm_id=?",
                (recorded_at, principal.actor_id, body.reason, issue_id, *scope(principal)),
            )
            result = issue_result(con.execute("SELECT * FROM feed_issues WHERE id=? AND tenant_id=? AND farm_id=?",
                                              (issue_id, *scope(principal))).fetchone())
            append_event(con, principal, "feed_issue.voided", issue_id, recorded_at,
                         {"input": payload, "original_issue": issue_result(issue),
                          "restored_quantity_kg": quantity_text(issue["quantity_mg"]),
                          "restored_cost": money_text(issue["cost_minor"]),
                          "currency": issue["currency"], "issue": result})
            save_result(con, principal, endpoint, key, request_hash, result, recorded_at)
            fail("feed_issue_void.before_commit")
        return JSONResponse(result, status_code=200)

    @app.get("/v1/farms/{farm_id}/cost-summary")
    async def cost_summary(farm_id: str, request: Request):
        _, principal = await authorize(request, farm_id, "operations.read")
        # One read transaction supplies a coherent receipt/issue snapshot.
        # Python integer aggregation avoids SQLite SUM overflow across many lots.
        with closing(db.connect()) as con:
            con.execute("BEGIN")
            lots = con.execute("SELECT currency,total_cost_minor FROM feed_lots "
                               "WHERE tenant_id=? AND farm_id=?", scope(principal)).fetchall()
            issues = con.execute("SELECT currency,cost_minor FROM feed_issues "
                                 "WHERE tenant_id=? AND farm_id=? AND state='active'",
                                 scope(principal)).fetchall()
            con.commit()
        totals = {}
        for row in lots:
            totals.setdefault(row["currency"], [0, 0])[0] += row["total_cost_minor"]
        for row in issues:
            totals.setdefault(row["currency"], [0, 0])[1] += row["cost_minor"]
        return {"by_currency": [
            {"currency": currency, "acquisition_cost": money_text(values[0]),
             "feed_expense": money_text(values[1])}
            for currency, values in sorted(totals.items())
        ]}

    return app

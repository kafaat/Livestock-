"""Independent local herd service: individual identity and weight facts only."""

import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated, Callable
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from common.api import DomainError, bearer_token, install_errors, require_key
from common.auth import AccessClient, Principal
from common.db import Database, canonical_json, fingerprint, now_utc
from services.herd.models import (
    AnimalCreate,
    WeightCreate,
    calendar_date,
    earliest_birth_date,
    offset_datetime,
    quantity_kg,
)


def _animal(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "farm_id": row["farm_id"],
        "tag": row["tag"],
        "species": row["species"],
        "sex": row["sex"],
        "breed": row["breed"],
        "birth": json.loads(row["birth_json"]),
        "dam_id": row["dam_id"],
        "sire_id": row["sire_id"],
        "recorded_at": row["recorded_at"],
        "recorded_by": row["recorded_by"],
        "version": row["version"],
    }


def _weight(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "farm_id": row["farm_id"],
        "animal_id": row["animal_id"],
        "quantity": row["original_quantity"],
        "unit": row["original_unit"],
        "quantity_kg": row["quantity_kg"],
        "observed_at": row["observed_at"],
        "method": row["method"],
        "source": row["source"],
        "recorded_at": row["recorded_at"],
        "recorded_by": row["recorded_by"],
        "version": row["version"],
    }


def _find_animal(connection: sqlite3.Connection, principal: Principal, animal_id: str) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM animals WHERE tenant_id = ? AND farm_id = ? AND id = ?",
        (principal.tenant_id, principal.farm_id, animal_id),
    ).fetchone()
    if row is None:
        raise DomainError(404, "animal_not_found", "Animal was not found in this farm.")
    return row


def _replay(
    connection: sqlite3.Connection,
    principal: Principal,
    endpoint: str,
    key: str,
    request_hash: str,
) -> dict | None:
    row = connection.execute(
        "SELECT request_hash, response_json FROM herd_idempotency "
        "WHERE tenant_id = ? AND farm_id = ? AND actor_id = ? AND endpoint = ? AND key = ?",
        (principal.tenant_id, principal.farm_id, principal.actor_id, endpoint, key),
    ).fetchone()
    if row is None:
        return None
    if row["request_hash"] != request_hash:
        raise DomainError(409, "idempotency_conflict", "Idempotency-Key was already used with different content.")
    return json.loads(row["response_json"])


def _record_result(
    connection: sqlite3.Connection,
    principal: Principal,
    endpoint: str,
    key: str,
    raw_payload: dict,
    result: dict,
    event_type: str,
    recorded_at: str,
) -> None:
    # Both immutable evidence and replay result are committed with the domain effect.
    connection.execute(
        "INSERT INTO herd_audit "
        "(id, tenant_id, farm_id, actor_id, event_type, resource_id, request_json, result_json, recorded_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (str(uuid4()), principal.tenant_id, principal.farm_id, principal.actor_id,
         event_type, result["id"], canonical_json(raw_payload), canonical_json(result), recorded_at),
    )
    connection.execute(
        "INSERT INTO herd_idempotency "
        "(tenant_id, farm_id, actor_id, endpoint, key, request_hash, response_json, recorded_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (principal.tenant_id, principal.farm_id, principal.actor_id, endpoint, key,
         fingerprint(raw_payload), canonical_json(result), recorded_at),
    )


def _validate_birth(birth: dict, today: date) -> None:
    if birth["mode"] == "known" and calendar_date(birth["date"]) > today:
        raise DomainError(422, "future_birth", "Known birth date cannot be in the future.")
    if birth["mode"] == "estimated" and calendar_date(birth["as_of"]) > today:
        raise DomainError(422, "future_age_estimate", "An age estimate cannot be dated in the future.")


def _validate_parent(
    connection: sqlite3.Connection,
    principal: Principal,
    parent_id: str | None,
    relation: str,
    animal: AnimalCreate,
) -> None:
    if parent_id is None:
        return
    parent = _find_animal(connection, principal, parent_id)
    required_sex = "female" if relation == "dam" else "male"
    if parent["species"] != animal.species or parent["sex"] != required_sex:
        raise DomainError(
            422, "invalid_parent", "Parent must have the same species and the required known sex.",
            {"relation": relation},
        )
    parent_birth = json.loads(parent["birth_json"])
    child_birth = animal.birth.model_dump()
    if parent_birth["mode"] == child_birth["mode"] == "known":
        if calendar_date(parent_birth["date"]) > calendar_date(child_birth["date"]):
            raise DomainError(422, "parent_born_after_child", "A parent cannot be born after its child.", {"relation": relation})


def create_app(
    db_path: str | Path,
    access_client: AccessClient,
    *,
    clock: Callable[[], datetime | str] | None = None,
) -> FastAPI:
    database = Database(db_path)
    database.initialize(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
    app = FastAPI(title="Livestock Herd v5", version="5.0.0")
    install_errors(app)
    app.state.database = database
    app.state.access_client = access_client

    def current_time() -> datetime:
        value = (clock or now_utc)()
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise RuntimeError("Herd clock must return a timezone-aware value.")
        return parsed.astimezone(timezone.utc)

    async def authorize(request: Request, farm_id: str, permission: str) -> Principal:
        principal = await access_client.authorize(bearer_token(request), farm_id, permission)
        if principal.farm_id != farm_id:
            raise DomainError(403, "farm_forbidden", "Farm access was not authorized.")
        return principal

    async def read_access(request: Request, farm_id: str) -> Principal:
        return await authorize(request, farm_id, "herd.read")

    async def write_access(request: Request, farm_id: str) -> Principal:
        return await authorize(request, farm_id, "herd.write")

    @app.get("/health/live")
    async def live():
        return {"status": "live", "service": "herd"}

    @app.get("/health/ready")
    async def ready():
        try:
            database.require_schema(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
            with closing(database.connect()) as connection:
                version = connection.execute("SELECT value FROM herd_meta WHERE name = 'schema_version'").fetchone()
                required_columns = {
                    "animals": "id, tenant_id, farm_id, tag, tag_key, species, sex, breed, birth_json, dam_id, sire_id, recorded_at, recorded_by, version",
                    "weights": "id, tenant_id, farm_id, animal_id, original_quantity, original_unit, quantity_kg, observed_at, method, source, recorded_at, recorded_by, version",
                    "herd_idempotency": "tenant_id, farm_id, actor_id, endpoint, key, request_hash, response_json, recorded_at",
                    "herd_audit": "id, tenant_id, farm_id, actor_id, event_type, resource_id, request_json, result_json, recorded_at",
                }
                for table, columns in required_columns.items():
                    connection.execute(f"SELECT {columns} FROM {table} LIMIT 0").fetchall()
                triggers = {
                    row["name"] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
                }
                if not {"weights_no_update", "weights_no_delete", "herd_audit_no_update", "herd_audit_no_delete"} <= triggers:
                    raise sqlite3.DatabaseError("Herd immutability protections are missing.")
                if version is None or version["value"] != "1":
                    raise sqlite3.DatabaseError("Unexpected herd schema version.")
        except sqlite3.Error as exc:
            raise DomainError(503, "database_not_ready", "Herd database schema is not ready.") from exc
        return {"status": "ready", "service": "herd", "schema_version": 1}

    @app.get("/v1/farms/{farm_id}/animals")
    async def list_animals(principal: Annotated[Principal, Depends(read_access)]):
        with closing(database.connect()) as connection:
            rows = connection.execute(
                "SELECT * FROM animals WHERE tenant_id = ? AND farm_id = ? ORDER BY recorded_at, id",
                (principal.tenant_id, principal.farm_id),
            ).fetchall()
        return {"items": [_animal(row) for row in rows]}

    @app.post("/v1/farms/{farm_id}/animals", status_code=201)
    async def create_animal(
        request: Request,
        payload: AnimalCreate,
        principal: Annotated[Principal, Depends(write_access)],
    ):
        key = require_key(request)
        raw_payload = await request.json()
        request_hash = fingerprint(raw_payload)
        with database.transaction() as connection:
            prior = _replay(connection, principal, "animals.create", key, request_hash)
            if prior is not None:
                return JSONResponse(prior, status_code=200)
            instant = current_time()
            birth = payload.birth.model_dump()
            _validate_birth(birth, instant.date())
            _validate_parent(connection, principal, payload.dam_id, "dam", payload)
            _validate_parent(connection, principal, payload.sire_id, "sire", payload)
            existing = connection.execute(
                "SELECT id FROM animals WHERE tenant_id = ? AND farm_id = ? AND tag_key = ?",
                (principal.tenant_id, principal.farm_id, payload.tag.casefold()),
            ).fetchone()
            if existing is not None:
                raise DomainError(409, "duplicate_tag", "Animal tag is already used in this farm.")
            animal_id, recorded_at = str(uuid4()), instant.isoformat()
            connection.execute(
                "INSERT INTO animals "
                "(id, tenant_id, farm_id, tag, tag_key, species, sex, breed, birth_json, dam_id, sire_id, recorded_at, recorded_by, version) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                (animal_id, principal.tenant_id, principal.farm_id, payload.tag, payload.tag.casefold(),
                 payload.species, payload.sex, payload.breed, canonical_json(birth), payload.dam_id,
                 payload.sire_id, recorded_at, principal.actor_id),
            )
            result = _animal(_find_animal(connection, principal, animal_id))
            _record_result(connection, principal, "animals.create", key, raw_payload, result, "animal.created", recorded_at)
        return JSONResponse(result, status_code=201)

    @app.get("/v1/farms/{farm_id}/animals/{animal_id}")
    async def get_animal(animal_id: UUID, principal: Annotated[Principal, Depends(read_access)]):
        with closing(database.connect()) as connection:
            return _animal(_find_animal(connection, principal, str(animal_id)))

    @app.get("/v1/farms/{farm_id}/animals/{animal_id}/weights")
    async def list_weights(animal_id: UUID, principal: Annotated[Principal, Depends(read_access)]):
        with closing(database.connect()) as connection:
            _find_animal(connection, principal, str(animal_id))
            rows = connection.execute(
                "SELECT * FROM weights WHERE tenant_id = ? AND farm_id = ? AND animal_id = ? ORDER BY recorded_at, id",
                (principal.tenant_id, principal.farm_id, str(animal_id)),
            ).fetchall()
        return {"items": [_weight(row) for row in rows]}

    @app.post("/v1/farms/{farm_id}/animals/{animal_id}/weights", status_code=201)
    async def create_weight(
        request: Request,
        animal_id: UUID,
        payload: WeightCreate,
        principal: Annotated[Principal, Depends(write_access)],
    ):
        key = require_key(request)
        raw_payload = await request.json()
        request_hash = fingerprint(raw_payload)
        endpoint = f"animals/{animal_id}/weights.create"
        with database.transaction() as connection:
            prior = _replay(connection, principal, endpoint, key, request_hash)
            if prior is not None:
                return JSONResponse(prior, status_code=200)
            animal = _find_animal(connection, principal, str(animal_id))
            instant = current_time()
            observation = offset_datetime(payload.observed_at)
            if observation > instant:
                raise DomainError(422, "future_observation", "Weight observation cannot be in the future.")
            birth_bound = earliest_birth_date(json.loads(animal["birth_json"]))
            if birth_bound is not None and observation.date() < birth_bound:
                raise DomainError(422, "observation_before_birth", "Observation predates the animal's known or earliest possible birth.")
            weight_id, recorded_at = str(uuid4()), instant.isoformat()
            connection.execute(
                "INSERT INTO weights "
                "(id, tenant_id, farm_id, animal_id, original_quantity, original_unit, quantity_kg, observed_at, method, source, recorded_at, recorded_by, version) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                (weight_id, principal.tenant_id, principal.farm_id, str(animal_id), payload.quantity,
                 payload.unit, quantity_kg(payload.quantity, payload.unit), payload.observed_at,
                 payload.method, payload.source, recorded_at, principal.actor_id),
            )
            result = _weight(connection.execute(
                "SELECT * FROM weights WHERE tenant_id = ? AND farm_id = ? AND id = ?",
                (principal.tenant_id, principal.farm_id, weight_id),
            ).fetchone())
            _record_result(connection, principal, endpoint, key, raw_payload, result, "weight.recorded", recorded_at)
        return JSONResponse(result, status_code=201)

    return app

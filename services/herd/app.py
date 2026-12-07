"""Livestock Core application factory and compatible Herd v5 entry points."""
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Callable
from uuid import UUID

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from common.api import DomainError, bearer_token, install_errors, require_key
from common.auth import AccessClient, Principal
from common.db import Database, fingerprint, now_utc
from services.herd.responses import Animal, Weight, Page
from services.herd.models import AnimalCreate, WeightCreate
from services.herd.animals import (WEIGHT_SELECT, _animal, _weight, _find_animal, _replay, _record_result, insert_animal, insert_weight)
from common.outbox import install_outbox_routes
from services.herd.migration import initialize, schema_v2
from services.herd.routes import install_core_routes


def create_app(
    db_path: str | Path,
    access_client: AccessClient,
    *,
    clock: Callable[[], datetime | str] | None = None,
    attachment_dir: str | Path | None = None,
    tracking_client=None,
) -> FastAPI:
    database = Database(db_path)
    initialize(database)
    app = FastAPI(title="Livestock Core", version="8.0.0")
    install_errors(app)
    app.state.database = database
    app.state.access_client = access_client
    app.state.tracking_client = tracking_client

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
            database.require_schema(schema_v2())
            with closing(database.connect()) as connection:
                version = connection.execute("SELECT value FROM herd_meta WHERE name = 'schema_version'").fetchone()
                if version is None or version["value"] != "2":
                    raise sqlite3.DatabaseError("Unexpected herd schema version.")
        except sqlite3.Error as exc:
            raise DomainError(503, "database_not_ready", "Herd database schema is not ready.") from exc
        return {"status": "ready", "service": "herd", "schema_version": 2}

    @app.get("/v1/farms/{farm_id}/animals", response_model=Page[Animal])
    async def list_animals(principal: Annotated[Principal, Depends(read_access)]):
        with closing(database.connect(principal=principal)) as connection:
            rows = connection.execute(
                "SELECT * FROM animals WHERE tenant_id = ? AND farm_id = ? ORDER BY recorded_at, id",
                (principal.tenant_id, principal.farm_id),
            ).fetchall()
        return {"items": [_animal(row) for row in rows]}

    @app.post("/v1/farms/{farm_id}/animals", status_code=201,response_model=Animal,responses={200:{"model":Animal}})
    async def create_animal(
        request: Request,
        payload: AnimalCreate,
        principal: Annotated[Principal, Depends(write_access)],
    ):
        key = require_key(request)
        raw_payload = await request.json()
        request_hash = fingerprint(raw_payload)
        with database.transaction(principal=principal) as connection:
            prior = _replay(connection, principal, "animals.create", key, request_hash)
            if prior is not None:
                return JSONResponse(prior, status_code=200)
            instant = current_time()
            result = insert_animal(connection, principal, payload, instant)
            recorded_at = instant.isoformat()
            _record_result(connection, principal, "animals.create", key, raw_payload, result, "animal.created", recorded_at)
        return JSONResponse(result, status_code=201)

    @app.get("/v1/farms/{farm_id}/animals/{animal_id}", response_model=Animal)
    async def get_animal(animal_id: UUID, principal: Annotated[Principal, Depends(read_access)]):
        with closing(database.connect(principal=principal)) as connection:
            return _animal(_find_animal(connection, principal, str(animal_id)))

    @app.get("/v1/farms/{farm_id}/animals/{animal_id}/weights", response_model=Page[Weight])
    async def list_weights(animal_id: UUID, principal: Annotated[Principal, Depends(read_access)]):
        with closing(database.connect(principal=principal)) as connection:
            _find_animal(connection, principal, str(animal_id))
            rows = connection.execute(
                WEIGHT_SELECT + "WHERE w.tenant_id = ? AND w.farm_id = ? AND w.animal_id = ? ORDER BY w.recorded_at, w.id",
                (principal.tenant_id, principal.farm_id, str(animal_id)),
            ).fetchall()
        return {"items": [_weight(row) for row in rows]}

    @app.post("/v1/farms/{farm_id}/animals/{animal_id}/weights", status_code=201,response_model=Weight,responses={200:{"model":Weight}})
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
        with database.transaction(principal=principal) as connection:
            prior = _replay(connection, principal, endpoint, key, request_hash)
            if prior is not None:
                return JSONResponse(prior, status_code=200)
            instant = current_time()
            result = insert_weight(connection, principal, str(animal_id), payload, instant)
            recorded_at = instant.isoformat()
            _record_result(connection, principal, endpoint, key, raw_payload, result, "weight.recorded", recorded_at)
        return JSONResponse(result, status_code=201)

    install_core_routes(app, database, authorize, current_time, attachment_dir)
    install_outbox_routes(app, database, access_client, producer="livestock-core", permission="herd.write")
    return app

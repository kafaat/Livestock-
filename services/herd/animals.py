"""Scoped v5-compatible animal/weight facts, replay receipts, audit, and registration history."""
import json
import sqlite3
from datetime import date, timedelta
from uuid import uuid4

from common.api import DomainError
from common.auth import Principal
from common.db import canonical_json, fingerprint
from common.outbox import append_event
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
        "purpose": row["purpose"],
        "status": row["status"],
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


WEIGHT_SELECT = """SELECT w.*, f.result_json AS provenance_json
    FROM weights AS w LEFT JOIN core_facts AS f ON f.tenant_id=w.tenant_id AND f.farm_id=w.farm_id
        AND f.subject_id=w.id AND f.kind='weight.provenance' """


def _weight(row: sqlite3.Row) -> dict:
    provenance = json.loads(row["provenance_json"]) if row["provenance_json"] else {
        "measurement_basis":"unknown","purpose":None,"calibration_ref":None}
    return {
        **provenance,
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
    # Clinical text and attachment bytes remain in their owner's storage.
    event_payload = {"resource_id": result["id"]}
    if event_type == "milk.observed":
        event_payload.update({k:result[k] for k in ("quantity","unit","level","disposition","measurement_status","species","activity")})
    if event_type == "milk.session.recorded":
        event_payload.update({"session_id": result["id"], "session_version": result["version"],
                              **{k:result[k] for k in ("quantity","unit","level","subject_id","species","activity","interval_start","interval_end")}})
    if event_type == "milk.disposition.recorded":
        event_payload.update({"session_id": result["session_id"], "session_version": result["version"],
                              "disposition_id": result["id"], **{k:result[k] for k in ("quantity","unit","disposition")}})
    if event_type == "milk.session.corrected":
        event_payload.update({"session_id": result["session_id"], "session_version": result["version"],
                              "correction_id": result["id"], **{k:result[k] for k in
                              ("target_type","target_id","previous_quantity","quantity","unit","previous_correction_id")}})
    append_event(connection, principal, producer="livestock-core", event_type=event_type,
                 resource_id=result["id"], aggregate_version=result.get("version",1),
                 operation_id=key, payload=event_payload,
                 occurred_at=result.get("occurred_at") or result.get("corrected_at") or result.get("interval_end") or result.get("effective_at") or result.get("observed_at") or recorded_at,
                 recorded_at=recorded_at)
    # Both immutable evidence and replay result are committed with the domain effect.
    connection.execute(
        "INSERT INTO herd_audit "
        "(id, tenant_id, farm_id, actor_id, event_type, resource_id, request_json, result_json, recorded_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (str(uuid4()), principal.tenant_id, principal.farm_id, principal.actor_id,
         event_type, result["id"], canonical_json({k:v for k,v in raw_payload.items() if k != "content_base64"}), canonical_json(result), recorded_at),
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
    earliest_parent = earliest_birth_date(parent_birth)
    if child_birth["mode"] == "estimated":
        latest_child = calendar_date(child_birth["as_of"]) - timedelta(days=child_birth["minimum_days"])
    elif child_birth["mode"] == "known":
        latest_child = calendar_date(child_birth["date"])
    else:
        latest_child = None
    if earliest_parent and latest_child and earliest_parent > latest_child:
        raise DomainError(422, "parent_born_after_child", "The parent birth bounds fall after its child's birth bounds.", {"relation": relation})


def identifier_fact(con, p, animal, old_tag, reason, when):
    con.execute("INSERT INTO core_identifiers (id,tenant_id,farm_id,animal_id,animal_version,old_tag,new_tag,reason,recorded_by,recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",(str(uuid4()),p.tenant_id,p.farm_id,animal["id"],animal["version"],old_tag,animal["tag"],reason,p.actor_id,when))


def insert_animal(connection, principal, payload, instant):
    birth = payload.birth.model_dump()
    _validate_birth(birth, instant.date())
    _validate_parent(connection, principal, payload.dam_id, "dam", payload)
    _validate_parent(connection, principal, payload.sire_id, "sire", payload)
    existing = connection.execute(
        "SELECT id FROM animals WHERE tenant_id = ? AND farm_id = ? AND tag_key = ?",
        (principal.tenant_id, principal.farm_id, (payload.tag.casefold() if payload.tag is not None else None)),
    ).fetchone()
    if existing is not None:
        raise DomainError(409, "duplicate_tag", "Animal tag is already used in this farm.")
    animal_id, recorded_at = str(uuid4()), instant.isoformat()
    connection.execute(
        "INSERT INTO animals "
        "(id, tenant_id, farm_id, tag, tag_key, species, sex, breed, birth_json, dam_id, sire_id, recorded_at, recorded_by, version) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
        (animal_id, principal.tenant_id, principal.farm_id, payload.tag, (payload.tag.casefold() if payload.tag is not None else None),
         payload.species, payload.sex, payload.breed, canonical_json(birth), payload.dam_id,
         payload.sire_id, recorded_at, principal.actor_id),
    )
    result = _animal(_find_animal(connection, principal, animal_id))
    record_registration(connection, principal.tenant_id, result)
    if payload.tag is not None:
        identifier_fact(connection, principal, result, None, "registration", recorded_at)
    return result


def insert_weight(connection, principal, animal_id, payload, instant):
    animal = _find_animal(connection, principal, str(animal_id))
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
    provenance = payload.model_dump(include={"measurement_basis","purpose","calibration_ref"})
    connection.execute("INSERT INTO core_facts (id,tenant_id,farm_id,kind,subject_id,occurred_at,recorded_at,result_json) VALUES (?,?,?,?,?,?,?,?)",
                       (str(uuid4()),principal.tenant_id,principal.farm_id,"weight.provenance",weight_id,
                        payload.observed_at,recorded_at,canonical_json(provenance)))
    result = _weight(connection.execute(
        WEIGHT_SELECT + "WHERE w.tenant_id = ? AND w.farm_id = ? AND w.id = ?",
        (principal.tenant_id, principal.farm_id, weight_id),
    ).fetchone())
    return result


def record_registration(con, tenant_id, animal):
    con.execute("INSERT INTO core_facts (id,tenant_id,farm_id,kind,subject_id,occurred_at,recorded_at,result_json) VALUES (?,?,?,?,?,?,?,?)",
                (str(uuid4()),tenant_id,animal["farm_id"],"animal.registered",animal["id"],animal["recorded_at"],
                 animal["recorded_at"],canonical_json(animal)))

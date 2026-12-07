"""Versioned identity changes, scoped parentage, and atomic offspring registration."""
import json
from pydantic import ValidationError

from services.herd.animals import (_animal, _validate_birth, _validate_parent, identifier_fact, insert_animal)
from services.herd.models import AnimalCreate, earliest_birth_date, offset_datetime
from services.herd.store import SCOPE, expect_version, fail, utc
from common.db import canonical_json


def identifiers(s, ident, body):
    before = s.animal(ident)
    expect_version(before,body.expected_version)
    tag = body.tag
    key = tag.casefold() if tag is not None else None
    if before["tag"] == tag:
        fail("unchanged_identifier","The selected identifier is already current.",409)
    duplicate = s.con.execute(f"SELECT id FROM animals WHERE {SCOPE} AND tag_key=? AND id<>?",(*s.scope,key,ident)).fetchone()
    if duplicate:
        fail("duplicate_tag","Animal tag is already used in this farm.",409)
    s.con.execute(f"UPDATE animals SET tag=?,tag_key=?,version=version+1 WHERE {SCOPE} AND id=?",
                  (tag,key,*s.scope,ident))
    updated = _animal(s.animal(ident))
    identifier_fact(s.con,s.p,updated,before["tag"],body.reason,s.when)
    return updated


def corrections(s, ident, body):
    before = s.animal(ident)
    expect_version(before,body.expected_version)
    original = _animal(before)
    fields = {k:original[k] for k in AnimalCreate.model_fields}
    fields.update(body.changes.model_dump(exclude_unset=True))
    try:
        corrected = AnimalCreate.model_validate(fields)
    except ValidationError:
        fail("invalid_correction","Corrected animal fields are invalid.")
    _validate_birth(corrected.birth.model_dump(),s.now.date())
    for relation in ("dam","sire"):
        parent = getattr(corrected,relation+"_id")
        _validate_parent(s.con,s.p,parent,relation,corrected)
    ancestors = [p for p in (corrected.dam_id, corrected.sire_id) if p]
    visited = set()
    while ancestors:
        parent = ancestors.pop()
        if parent == ident:
            fail("pedigree_cycle","Parentage would create a cycle.")
        if parent not in visited:
            visited.add(parent)
            row = s.animal(parent)
            ancestors.extend(x for x in (row["dam_id"],row["sire_id"]) if x)
    birth = corrected.birth.model_dump()
    lower = earliest_birth_date(birth)
    if lower:
        observations = s.con.execute(f"SELECT observed_at FROM weights WHERE {SCOPE} AND animal_id=?",(*s.scope,ident))
        if any(offset_datetime(x["observed_at"]).date()<lower for x in observations):
            fail("invalid_chronology","Correction conflicts with a recorded weight.")
        for row in s.con.execute(f"SELECT kind,result_json FROM core_facts WHERE {SCOPE} AND subject_id=?",(*s.scope,ident)):
            fact = json.loads(row["result_json"])
            when = fact.get("occurred_at") or fact.get("interval_start")
            if when and offset_datetime(when).date()<lower:
                fail("invalid_chronology","Correction conflicts with a recorded observation.")
    s.con.execute(f"UPDATE animals SET species=?,sex=?,breed=?,birth_json=?,dam_id=?,sire_id=?,version=version+1 WHERE {SCOPE} AND id=?",
                  (corrected.species,corrected.sex,corrected.breed,canonical_json(birth),corrected.dam_id,corrected.sire_id,*s.scope,ident))
    children = s.con.execute(f"SELECT * FROM animals WHERE {SCOPE} AND (dam_id=? OR sire_id=?)",(*s.scope,ident,ident))
    for child in children:
        raw = _animal(child)
        child_model = AnimalCreate.model_validate({k:raw[k] for k in AnimalCreate.model_fields})
        _validate_parent(s.con,s.p,ident,"dam" if child["dam_id"]==ident else "sire",child_model)
    if before["species"] != corrected.species:
        membership = s.last_membership(ident)
        if membership and membership["group_id"] and s.group(membership["group_id"])["species"] != corrected.species:
            fail("group_species_mismatch","Correction conflicts with current membership.")
    return _animal(s.animal(ident))


def lifecycle(s, ident, body):
    before = s.animal(ident)
    expect_version(before,body.expected_version)
    s.animal_time(before, body.effective_at)
    when = utc(body.effective_at)
    if before["lifecycle_at"] and when < before["lifecycle_at"]:
        fail("lifecycle_time_conflict","A later lifecycle transition has already been recorded.",409)
    if before["status"] != "active":
        fail("inactive_animal","An animal that has left the farm cannot change purpose or lifecycle.",409)
    membership = s.last_membership(ident)
    if body.status and body.status != "active" and membership and membership["group_id"]:
        fail("membership_conflict","Record a group departure before a farm exit.",409)
    s.con.execute(f"UPDATE animals SET status=?,purpose=?,lifecycle_at=?,version=version+1 WHERE {SCOPE} AND id=?",
                  (body.status or before["status"],body.purpose or before["purpose"],when,*s.scope,ident))
    return _animal(s.animal(ident))


def births(s, ident, body):
    dam = s.animal(body.dam_id)
    s.animal_time(dam,body.occurred_at)
    birth = {"mode":"known","date":offset_datetime(body.occurred_at).date().isoformat()}
    children = []
    for child in body.offspring:
        animal = AnimalCreate(**child.model_dump(),species=dam["species"],birth=birth,dam_id=body.dam_id,sire_id=body.sire_id)
        children.append(insert_animal(s.con,s.p,animal,s.now))
    data = body.model_dump()
    data["offspring"] = children
    return s.record("births", body.dam_id,data,body.occurred_at)


def reproduction(s, ident, body):
    animal = s.animal(body.animal_id)
    s.animal_time(animal,body.occurred_at)
    if body.kind == "pregnancy" and animal["sex"] != "female":
        fail("invalid_parent","Pregnancy observation requires a female animal.")
    if body.mate_id:
        mate = s.animal(body.mate_id)
        s.animal_time(mate,body.occurred_at)
        if body.kind != "mating" or animal["species"] != mate["species"] or {animal["sex"],mate["sex"]} != {"male","female"}:
            fail("invalid_mating","Mating partners must have compatible species and recorded sex.")
    return s.record("reproduction",body.animal_id,body.model_dump(),body.occurred_at)

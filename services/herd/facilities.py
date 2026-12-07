"""Facility revisions, dated housing assignments and water observations."""
import json
from uuid import uuid4

from services.herd.store import SCOPE, expect_version, fail, interval, utc


def current_revision(s, facility_id, as_of=None):
    original = s.fact("facilities", facility_id)
    if original["facility_id"] != facility_id:
        fail("facility_not_found", "Use the stable facility identity.", 404)
    where = f"{SCOPE} AND kind='facilities' AND subject_id=?"
    args = [*s.scope, facility_id]
    if as_of is not None:
        where += " AND occurred_at<=?"
        args.append(utc(as_of))
    row = s.con.execute(
        f"SELECT result_json FROM core_facts WHERE {where} ORDER BY occurred_at DESC LIMIT 1", args,
    ).fetchone()
    if not row:
        fail("facility_not_effective", "No facility version was effective at that time.")
    return json.loads(row["result_json"])


def validated_revision(s, facility_id, version, kind, when):
    facility = current_revision(s, facility_id, when)
    if facility["version"] != version or facility["kind"] != kind:
        fail("facility_version_conflict", "Facility kind or version is incompatible with the observation.")
    return facility


def create(s, ident, body):
    s.past(body.effective_at)
    facility_id = str(uuid4())
    data = {**body.model_dump(), "facility_id":facility_id, "reason":None}
    return s.record("facilities", facility_id, data, body.effective_at, record_id=facility_id)


def revise(s, ident, body):
    prior = current_revision(s, ident)
    expect_version(prior, body.expected_version)
    s.past(body.effective_at)
    if utc(body.effective_at) <= utc(prior["effective_at"]):
        fail("facility_time_conflict", "A later revision requires a later effective time.", 409)
    data = {**body.model_dump(exclude={"expected_version"}), "kind":prior["kind"], "facility_id":ident}
    return s.record("facilities", ident, data, body.effective_at, version=prior["version"] + 1)


def list_latest(s, limit, offset):
    rows = s.con.execute(
        "SELECT result_json FROM (SELECT result_json,subject_id,ROW_NUMBER() OVER "
        f"(PARTITION BY subject_id ORDER BY occurred_at DESC) AS position FROM core_facts WHERE {SCOPE} "
        "AND kind='facilities') AS ranked WHERE position=1 ORDER BY subject_id LIMIT ? OFFSET ?",
        (*s.scope, limit, offset),
    )
    return [json.loads(row["result_json"]) for row in rows]


def occupancy_state(s, opening):
    if opening["ends_at"]:
        return opening
    row = s.con.execute(
        f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='housing.ended' AND subject_id=?",
        (*s.scope, opening["id"]),
    ).fetchone()
    if not row:
        return opening
    closure = json.loads(row["result_json"])
    return {**opening, "ends_at":closure["ended_at"], "version":2, "exit_record_id":closure["id"]}


def subject_at_start(s, body):
    if body.subject_type == "individual":
        animal = s.animal(body.subject_id)
        s.animal_time(animal, body.starts_at)
        if body.observed_headcount not in {None,1}:
            fail("occupancy_count_conflict", "An individual assignment refers to one animal.")
        return [body.subject_id], 1, "individual_identity", None
    snapshot = s.snapshot(body.subject_id, body.starts_at)
    observed = body.observed_headcount
    if observed is not None and (observed < snapshot["identified_headcount"] or
            snapshot["complete"] and observed != snapshot["total_headcount"]):
        fail("occupancy_count_conflict", "Observed headcount conflicts with the historical group roster.")
    if observed is not None:
        return snapshot["animal_ids"], observed, "observed_count", snapshot["version"]
    return snapshot["animal_ids"], snapshot["total_headcount"], "group_snapshot", snapshot["version"]


def check_capacity(s, body, facility, animal_ids, count):
    start = utc(body.starts_at)
    end = utc(body.ends_at) if body.ends_at else None
    query = f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='housing/occupancies'"
    args = list(s.scope)
    if end:
        query += " AND occurred_at<?"
        args.append(end)
    # Sweep changes at matching instants together for half-open intervals.
    changes = {start:count or 0}
    has_unknown = count is None or facility["capacity_headcount"] is None
    ids = set(animal_ids)
    for row in s.con.execute(query, args):
        peer = occupancy_state(s, json.loads(row["result_json"]))
        peer_end = utc(peer["ends_at"]) if peer["ends_at"] else None
        if peer_end and peer_end <= start:
            continue
        same_subject = (peer["subject_type"], peer["subject_id"]) == (body.subject_type, body.subject_id)
        if same_subject or ids.intersection(peer["animal_ids_at_start"]):
            fail("occupancy_overlap", "The observed subject already has overlapping housing.", 409)
        if peer["facility_id"] != body.facility_id:
            continue
        if peer["assigned_headcount"] is None:
            has_unknown = True
            continue
        begin = max(start, utc(peer["starts_at"]))
        changes[begin] = changes.get(begin, 0) + peer["assigned_headcount"]
        if peer_end and (end is None or peer_end < end):
            changes[peer_end] = changes.get(peer_end, 0) - peer["assigned_headcount"]
    current = 0
    for time in sorted(changes):
        current += changes[time]
        if facility["capacity_headcount"] is not None and current > facility["capacity_headcount"]:
            fail("housing_capacity_conflict", "Observed occupants exceed the recorded capacity.", 409)
    return "undetermined" if has_unknown else "within_recorded_capacity"


def occupancy(s, ident, body):
    s.past(body.starts_at)
    if body.ends_at:
        interval(body.starts_at, body.ends_at)
        s.past(body.ends_at)
    facility = validated_revision(s, body.facility_id, body.facility_version, "housing", body.starts_at)
    ids, count, basis, group_version = subject_at_start(s, body)
    assessment = check_capacity(s, body, facility, ids, count)
    data = {**body.model_dump(), "assigned_headcount":count, "headcount_source":basis,
            "animal_ids_at_start":ids, "group_version":group_version, "exit_record_id":None,
            "capacity_assessment_at_entry":assessment}
    return s.record("housing/occupancies", body.facility_id, data, body.starts_at)


def end(s, ident, body):
    opening = occupancy_state(s, s.fact("housing/occupancies", ident))
    expect_version(opening, body.expected_version)
    if opening["ends_at"]:
        fail("occupancy_closed", "An exit has already been recorded.", 409)
    interval(opening["starts_at"], body.ended_at)
    s.past(body.ended_at)
    return s.record("housing.ended", ident, {**body.model_dump(), "occupancy_id":ident}, body.ended_at, version=2)


def water(s, ident, body):
    s.past(body.observed_at)
    validated_revision(s, body.facility_id, body.facility_version, "water", body.observed_at)
    if body.group_id:
        s.state(body.group_id, body.observed_at)
    if (body.quantity is None) != (body.unit is None):
        fail("water_unit_required", "Recorded water quantity and unit must be supplied together.")
    if body.kind != "inspection" and body.quantity is None:
        fail("water_quantity_required", "A measured water quantity is required.")
    return s.record("watering/observations", body.facility_id, body.model_dump(), body.observed_at)

"""Human follow-up aggregates over immutable Core facts; no medical inference."""
import json
from uuid import uuid4

from services.herd import clinical, contracts as c, records
from services.herd.store import SCOPE, expect_version, fail, utc


def outcomes(s, case_id):
    rows = s.con.execute(
        f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='follow-up/outcomes' AND subject_id=?",
        (*s.scope, case_id),
    )
    return sorted((json.loads(row["result_json"]) for row in rows), key=lambda row: row["version"])


def state(s, case):
    history = outcomes(s, case["id"])
    latest = history[-1] if history else None
    return {**case, "version": latest["version"] if latest else 1,
            "state": latest["state"] if latest else "open", "latest_outcome": latest,
            "task": s.fact("tasks", case["task_id"])}


def health_source(s, body):
    record = clinical.linked_record(s, body.source_id, body.animal_id, body.opened_at, {"observation"})
    return {"producer": "livestock-core", "resource_kind": "health_observation", "resource_id": record["id"],
            "version": record["version"], "animal_id": record["animal_id"], "farm_id": record["farm_id"],
            "observed_at": record["occurred_at"], "recorded_at": record["recorded_at"],
            "captured_at": s.when,
            "recorded_by": record["recorded_by"], "source_reference": record["source"],
            "observation": record["description"], "review_outcome": None, "reviewed_at": None, "reviewer_id": None}


def create(s, ident, body):
    animal = s.animal(body.animal_id)
    s.animal_time(animal, body.opened_at)
    if utc(body.due_at) < utc(body.opened_at):
        fail("follow_up_due_before_open", "The task due time cannot precede the case opening.")
    if body.source_kind == "health_observation":
        snapshot = health_source(s, body)
    else:
        snapshot = s.prepared.get("source_snapshot")
        if snapshot is None:
            fail("tracking_unavailable", "The alert owner could not confirm the source.", 503)
    if snapshot["animal_id"] != body.animal_id or snapshot["farm_id"] != s.p.farm_id:
        fail("follow_up_source_mismatch", "Source evidence belongs to a different animal or farm.", 409)
    expect_version(snapshot, body.expected_source_version)
    if utc(snapshot["observed_at"]) > utc(body.opened_at):
        fail("follow_up_before_observation", "The case opening precedes the source observation.")
    s.animal_time(animal, snapshot["observed_at"])
    source_subject = body.source_kind + ":" + body.source_id
    rows = s.con.execute(
        f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='follow-up/cases' AND subject_id=?",
        (*s.scope, source_subject),
    )
    for row in rows:
        existing = json.loads(row["result_json"])
        if existing["category"] != body.category:
            continue
        current = state(s, existing)
        if current["state"] == "open":
            fail("follow_up_already_open", "An open follow-up already exists for this source and category.", 409)
        if utc(body.opened_at) < utc(current["latest_outcome"]["occurred_at"]):
            fail("follow_up_reopen_time", "A new follow-up cannot open before the previous case's closing outcome.", 409)

    case_id = str(uuid4())
    health_case = None
    if body.category == "clinical":
        health_case = clinical.health(s, None, c.Health(
            animal_id=body.animal_id, kind="case", occurred_at=body.opened_at,
            source=body.source, description=body.note,
            related_record_id=body.source_id if body.source_kind == "health_observation" else None))
    task = s.record("tasks", case_id,
        {"title": body.task_title, "due_at": body.due_at, "source": body.source, "plan_id": None,
         "follow_up_case_id": case_id, "animal_id": body.animal_id, "visibility": body.category}, body.due_at)
    case = s.record("follow-up/cases", source_subject,
        {**body.model_dump(exclude={"expected_source_version"}), "source_snapshot": snapshot,
         "task_id": task["id"], "health_case_id": health_case["id"] if health_case else None,
         "state": "open", "basis": "explicit_human_follow_up"}, body.opened_at, record_id=case_id)
    return state(s, case)


def outcome(s, ident, body):
    case = state(s, s.fact("follow-up/cases", ident))
    expect_version(case, body.expected_version)
    if case["state"] == "closed":
        fail("follow_up_closed", "This case already has an explicit closing outcome.", 409)
    s.past(body.occurred_at)
    previous_time = case["latest_outcome"]["occurred_at"] if case["latest_outcome"] else case["opened_at"]
    if utc(body.occurred_at) < utc(previous_time):
        fail("follow_up_outcome_time", "The human outcome precedes the case or its latest outcome.", 409)
    closing = body.outcome in {"resolved", "dismissed"}
    if closing and body.task_outcome != "completed":
        fail("follow_up_incomplete_task", "Closing the follow-up requires an explicitly completed task.")
    execution = records.execution(s, case["task_id"], c.Execution(
        occurred_at=body.occurred_at, source=body.source, outcome=body.task_outcome, note=body.note))
    health_record = None
    if case["category"] == "clinical":
        health_record = clinical.health(s, None, c.Health(
            animal_id=case["animal_id"], kind="follow_up", occurred_at=body.occurred_at,
            source=body.source, description=body.note, related_record_id=case["health_case_id"],
            case_id=case["health_case_id"]))
    return s.record("follow-up/outcomes", ident,
        {**body.model_dump(exclude={"expected_version"}), "case_id": ident, "animal_id": case["animal_id"],
         "category": case["category"], "state": "closed" if closing else "open",
         "task_id": case["task_id"], "execution_id": execution["id"],
         "health_record_id": health_record["id"] if health_record else None, "basis": "explicit_human_outcome"},
        body.occurred_at, version=case["version"] + 1)

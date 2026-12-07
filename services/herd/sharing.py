"""Revocable farm-specific resource grants and minimal collaborator representations."""
import json

from services.herd.store import SCOPE, expect_version, fail, interval, utc
from services.herd import task_visibility


def state(s, grant):
    revoked = s.con.execute(
        f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='sharing.revoked' AND subject_id=?",
        (*s.scope, grant["id"]),
    ).fetchone()
    if revoked:
        revocation = json.loads(revoked["result_json"])
        return {**grant, "state":"revoked", "version":2, "revocation_id":revocation["id"],
                "revoked_by":revocation["recorded_by"], "revoked_at":revocation["recorded_at"],
                "revocation_reason":revocation["reason"]}
    instant = utc(s.when)
    if instant < utc(grant["valid_from"]):
        phase = "scheduled"
    elif instant >= utc(grant["valid_until"]):
        phase = "expired"
    else:
        phase = "active"
    return {**grant, "state":phase}


def records(s, grantee):
    rows = s.con.execute(
        f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='sharing/grants' AND subject_id=? ORDER BY occurred_at,id",
        (*s.scope, grantee),
    )
    for row in rows:
        yield state(s, json.loads(row["result_json"]))


def grant(s, ident, body):
    interval(body.valid_from, body.valid_until)
    if body.resource_type == "animal":
        if body.can_execute:
            fail("invalid_grant", "Only a task may grant execution.")
        s.animal(body.resource_id)
    else:
        if body.can_locate:
            fail("invalid_location_grant", "Only an animal may grant access to location.")
        task = s.fact("tasks", body.resource_id)
        if task_visibility.clinical_task(s,task):
            fail("clinical_task_not_shareable", "Clinical follow-up tasks cannot be shared through general task grants.")
    for existing in records(s, body.grantee_id):
        if (existing["state"] != "revoked" and existing["resource_type"] == body.resource_type
                and existing["resource_id"] == body.resource_id and utc(existing["valid_from"]) < utc(body.valid_until)
                and utc(existing["valid_until"]) > utc(body.valid_from)):
            fail("overlapping_grant", "A grant already covers the same resource in this interval.", 409)
    return state(s, s.record("sharing/grants", body.grantee_id, body.model_dump(), body.valid_from))


def revoke(s, ident, body):
    existing = state(s, s.fact("sharing/grants", ident))
    expect_version(existing, body.expected_version)
    if existing["state"] == "revoked":
        fail("grant_revoked", "The grant was already revoked.", 409)
    data = {"grant_id":ident, "resource_type":existing["resource_type"], "resource_id":existing["resource_id"],
            "grantee_id":existing["grantee_id"], "reason":body.reason, "state":"revoked"}
    return s.record("sharing.revoked", ident, data, s.when, version=2)


def visible(s, resource_type, limit, offset):
    items = []
    position = 0
    for grant in records(s, s.p.actor_id):
        if grant["state"] != "active" or grant["resource_type"] != resource_type:
            continue
        if resource_type == "task" and task_visibility.clinical_task(s,s.fact("tasks",grant["resource_id"])):
            continue
        if position >= offset:
            if resource_type == "animal":
                row = s.animal(grant["resource_id"])
                item = {key:row[key] for key in ("id","farm_id","tag","species","sex","status","purpose")}
                item["can_locate"] = grant.get("can_locate", False)
            else:
                task = s.fact("tasks",grant["resource_id"])
                item = {key:task[key] for key in ("id","title","due_at")}
                item["can_execute"] = grant["can_execute"]
            items.append(item)
        if len(items) == limit:
            break
        position += 1
    return items


def require_execution(s, task_id, occurred_at):
    if task_visibility.clinical_task(s,s.fact("tasks",task_id)):
        fail("shared_task_unavailable", "Task execution is not shared with this account.", 404)
    for grant in records(s, s.p.actor_id):
        if (grant["state"] == "active" and grant["resource_type"] == "task" and grant["resource_id"] == task_id
                and grant["can_execute"] and utc(grant["valid_from"]) <= utc(occurred_at) < utc(grant["valid_until"])):
            return
    fail("shared_task_unavailable", "Task execution is not shared with this account for the requested interval.", 404)

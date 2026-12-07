"""Clinical tasks retain their authorization boundary through generic surfaces."""
from itertools import islice
import json

from services.herd.store import SCOPE, fail


def clinical_task(s, task):
    if task.get("visibility") == "clinical":
        return True
    case_id = task.get("follow_up_case_id")
    return bool(case_id and s.fact("follow-up/cases", case_id)["category"] == "clinical")


def require_task(s, task, permission):
    if clinical_task(s, task) and permission not in s.permissions:
        fail("clinical_permission_required", "Current clinical permission is required for this resource.", 403)


def clinical_attachment(s, metadata):
    return metadata["resource_type"] == "task" and clinical_task(s, s.fact("tasks", metadata["resource_id"]))


def collection(s, kind, limit, offset, include_clinical):
    rows = s.con.execute(f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind=? ORDER BY occurred_at,recorded_at,id",
                         (*s.scope, kind))
    def admitted():
        for row in rows:
            item = json.loads(row["result_json"])
            clinical = clinical_task(s, item) if kind == "tasks" else clinical_attachment(s, item)
            if include_clinical or not clinical:
                if kind == "attachments":
                    item = {**item, "category": "clinical" if clinical else "general"}
                yield item
    return list(islice(admitted(), offset, offset + limit))

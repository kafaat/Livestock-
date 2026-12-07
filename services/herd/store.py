"""Scoped access to immutable records and point-in-time group state."""
import json
from datetime import timezone
from uuid import uuid4

from common.api import DomainError
from common.db import canonical_json
from services.herd.animals import _find_animal
from services.herd.models import earliest_birth_date, offset_datetime

SCOPE = "tenant_id=? AND farm_id=?"


def fail(code, message, status=422):
    raise DomainError(status, code, message)


def utc(value):
    return offset_datetime(value).astimezone(timezone.utc).isoformat(timespec="microseconds")


class Store:
    def __init__(self, con, principal, now, attachment_dir=None, *, prepared=None, permissions=()):
        self.con = con
        self.p = principal
        self.scope = (principal.tenant_id, principal.farm_id)
        self.now = now
        self.when = now.isoformat()
        self.attachment_dir = attachment_dir
        self.created_files = []
        self.prepared = prepared or {}
        self.permissions = frozenset(permissions)

    def animal(self, animal_id):
        return _find_animal(self.con, self.p, animal_id)

    def past(self, time):
        if offset_datetime(time) > self.now:
            fail("future_event", "An observed event cannot be in the future.")
        return utc(time)

    def animal_time(self, animal, time):
        self.past(time)
        bound = earliest_birth_date(json.loads(animal["birth_json"]))
        if bound is not None and offset_datetime(time).date() < bound:
            fail("before_birth", "Observation precedes the earliest supported birth date.")

    def record(self, kind, subject, body, occurred_at, *, record_id=None, version=1):
        ident = record_id or str(uuid4())
        result = {**body,"id":ident,"farm_id":self.p.farm_id,"version":version,
                  "recorded_at":self.when,"recorded_by":self.p.actor_id}
        self.con.execute("INSERT INTO core_facts (id,tenant_id,farm_id,kind,subject_id,occurred_at,recorded_at,result_json) "
                         "VALUES (?,?,?,?,?,?,?,?)",(ident,*self.scope,kind,subject,utc(occurred_at),self.when,canonical_json(result)))
        return result

    def fact(self, kind, ident):
        row = self.con.execute(f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind=? AND id=?",
                               (*self.scope,kind,ident)).fetchone()
        if row is None:
            fail("resource_not_found","Record was not found in this farm.",404)
        return json.loads(row["result_json"])

    def records(self, kind, limit, offset, subject=None):
        where = f"{SCOPE} AND kind=?"
        args = [*self.scope,kind]
        if subject is not None:
            where += " AND subject_id=?"
            args.append(subject)
        rows = self.con.execute(f"SELECT result_json FROM core_facts WHERE {where} ORDER BY occurred_at,recorded_at,id LIMIT ? OFFSET ?",
                                (*args,limit,offset))
        return [json.loads(row["result_json"]) for row in rows]

    def group(self, gid):
        group = self.con.execute(f"SELECT id,name,species FROM core_groups WHERE {SCOPE} AND id=?",(*self.scope,gid)).fetchone()
        if group is None:
            fail("group_not_found","Group was not found in this farm.",404)
        return dict(group)

    def state(self, gid, as_of=None):
        where = f"{SCOPE} AND group_id=?"
        args = [*self.scope,gid]
        if as_of is not None:
            where += " AND effective_at<=?"
            args.append(utc(as_of))
        row = self.con.execute(f"SELECT * FROM core_group_states WHERE {where} ORDER BY version DESC LIMIT 1",args).fetchone()
        if row is None:
            fail("group_not_observed","There is no group observation for that time.",404)
        return row

    def snapshot(self, gid, as_of):
        group = self.group(gid)
        state = self.state(gid,as_of)
        rows = self.con.execute(
            "SELECT animal_id FROM (SELECT animal_id,group_id,ROW_NUMBER() OVER "
            f"(PARTITION BY animal_id ORDER BY animal_version DESC) AS position FROM core_memberships WHERE {SCOPE} AND effective_at<=?) AS members "
            "WHERE position=1 AND group_id=? ORDER BY animal_id",(*self.scope,utc(as_of),gid))
        ids = [row["animal_id"] for row in rows]
        counted = state["counted_headcount"]
        return {**group,"farm_id":self.p.farm_id,"group_id":gid,"source":"livestock-core","observed_at":state["effective_at"],"as_of":as_of,
                "animal_ids":ids,"counted_headcount":counted,"identified_headcount":len(ids),
                "total_headcount":None if counted is None else counted+len(ids),"complete":counted is not None,
                "version":state["version"]}

    def last_membership(self, animal_id):
        return self.con.execute(f"SELECT * FROM core_memberships WHERE {SCOPE} AND animal_id=? ORDER BY animal_version DESC LIMIT 1",
                                (*self.scope,animal_id)).fetchone()


def expect_version(row, expected):
    if row["version"] != expected:
        raise DomainError(409,"version_conflict","The resource version has changed.",{"current_version":row["version"]})


def interval(start,end):
    if offset_datetime(start) >= offset_datetime(end):
        fail("invalid_interval","The interval must have a positive duration.")

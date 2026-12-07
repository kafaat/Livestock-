"""Historically bound expense allocations using exact integer largest remainders."""
from contextlib import closing
import json
import re
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Request
from pydantic import Field, model_validator
from starlette.responses import JSONResponse

from common.api import DomainError, require_key
from common.db import canonical_json, fingerprint
from common.outbox import append_event
from services.economics.app import Input, Label, money, timestamp

SCOPE="tenant_id=? AND farm_id=?"


class Center(Input):
    center_id: Label
    source: Label
    weight: str | None
    species: Literal["sheep","goat","cattle"] | None = None
    activity: Label | None = None

    @model_validator(mode="after")
    def valid_basis(self):
        if self.weight is not None and not re.fullmatch(r"(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,6})?",self.weight):
            raise ValueError("Use a nonnegative documented weight with at most six decimal places.")
        return self


class Policy(Input):
    name: Label
    period_start: str
    period_end: str
    basis: Literal["head_days","labor_hours","actual_issue"]
    source: Label
    centers: list[Center]=Field(min_length=1,max_length=64)

    @model_validator(mode="after")
    def period_and_centers(self):
        if timestamp(self.period_start)>=timestamp(self.period_end):
            raise ValueError("An allocation period requires a positive duration.")
        if len({c.center_id for c in self.centers})!=len(self.centers):
            raise ValueError("The same cost center cannot occur twice in a policy.")
        return self


class PolicyRevision(Policy):
    expected_version:int=Field(ge=1,le=2**63-1)


class Allocate(Input):
    policy_id: str
    policy_version: int=Field(ge=1,le=2**63-1)
    source_event_ids: list[str]=Field(min_length=1,max_length=64)

    @model_validator(mode="after")
    def ids(self):
        for identifier in [self.policy_id,*self.source_event_ids]:
            if str(UUID(identifier))!=identifier:
                raise ValueError("Canonical UUID required.")
        if len(set(self.source_event_ids))!=len(self.source_event_ids):
            raise ValueError("Repeated source event.")
        return self


def weights(policy):
    result={}
    for center in policy["centers"]:
        weight=center["weight"]
        if weight is None:
            raise DomainError(422,"INCOMPLETE_BASIS","دليل أساس التوزيع غير مكتمل.")
        whole,_,fraction=weight.partition(".")
        result[center["center_id"]]=int(whole)*1_000_000+int(fraction.ljust(6,"0"))
    if not sum(result.values()):
        raise DomainError(422,"EMPTY_BASIS","مجموع أساس التوزيع يساوي صفرًا.")
    return result


def distribute(amount,parts):
    total=sum(parts.values())
    quotients={name:divmod(amount*value,total) for name,value in parts.items()}
    allocated={name:whole for name,(whole,_) in quotients.items()}
    ranking=sorted(parts,key=lambda name:(-quotients[name][1],name))
    for name in ranking[:amount-sum(allocated.values())]:
        allocated[name]+=1
    return {name:money(value) for name,value in allocated.items()}


def expense_history(con,scope):
    rows=con.execute(f"SELECT * FROM economic_receipts WHERE {SCOPE} AND producer='supply-service' "
                     "ORDER BY source_sequence",scope).fetchall()
    facts={}
    changed=set()
    for row in rows:
        event=json.loads(row["envelope_json"])
        fact=json.loads(row["projected_json"])
        if fact.get("kind")!="cost":
            continue
        if event["event_type"]=="feed_issue.voided":
            changed.add(event["resource_id"])
        elif event["event_type"]=="stock.movement_recorded" and event["payload"]["record"]["stock_direction"]=="increase":
            record=event["payload"]["record"]
            reference=record.get("issue_id") or record.get("movement_id")
            if reference:
                changed.add(reference)
        facts[row["event_id"]]=(event,fact,row["payload_hash"])
    last=rows[-1]["source_sequence"] if rows else 0
    return facts,changed,last,(len(rows)==last)


def install(app,db,authorize,now):
    def write(p,key,endpoint,body,event_type,apply):
        scope=(p.tenant_id,p.farm_id)
        digest=fingerprint(body.model_dump())
        identity=(*scope,p.actor_id,endpoint,key)
        with db.transaction(principal=p) as con:
            old=con.execute("SELECT request_hash,response_json FROM allocation_requests "
                            f"WHERE {SCOPE} AND actor_id=? AND endpoint=? AND operation_id=?",identity).fetchone()
            if old:
                if old["request_hash"]!=digest:
                    raise DomainError(409,"IDEMPOTENCY_CONFLICT","المعرف مستخدم لمحتوى آخر.")
                return JSONResponse(json.loads(old["response_json"]))
            stamp=now().isoformat()
            result=apply(con,scope,stamp)
            con.execute("INSERT INTO allocation_requests VALUES (?,?,?,?,?,?,?)",(*identity,digest,canonical_json(result)))
            append_event(con,p,producer="economics-service",event_type=event_type,resource_id=result["id"],
                         aggregate_version=result["version"],operation_id=key,occurred_at=stamp,recorded_at=stamp,payload=result)
        return JSONResponse(result,status_code=201)

    def store_policy(con,scope,stamp,p,body,identifier,version):
        result=dict(body.model_dump(exclude={"expected_version"}),id=identifier,farm_id=p.farm_id,version=version,
                    recorded_at=stamp,recorded_by=p.actor_id)
        con.execute("INSERT INTO allocation_policies VALUES (?,?,?,?,?)",(*scope,identifier,version,canonical_json(result)))
        return result

    @app.get("/v1/farms/{farm_id}/allocation-policies")
    async def policies(farm_id:str,request:Request):
        p=await authorize(request,farm_id,"economics.read")
        with closing(db.connect(principal=p)) as con:
            rows=con.execute(f"SELECT record_json FROM allocation_policies WHERE {SCOPE} ORDER BY id,version",(p.tenant_id,p.farm_id))
            return {"items":[json.loads(r["record_json"]) for r in rows]}

    @app.post("/v1/farms/{farm_id}/allocation-policies")
    async def policy(farm_id:str,body:Policy,request:Request):
        p=await authorize(request,farm_id,"economics.write")
        return write(p,require_key(request),"allocation.policy",body,"allocation.policy_recorded",
                     lambda con,scope,stamp:store_policy(con,scope,stamp,p,body,str(uuid4()),1))

    @app.post("/v1/farms/{farm_id}/allocation-policies/{policy_id}/versions")
    async def revision(farm_id:str,policy_id:str,body:PolicyRevision,request:Request):
        p=await authorize(request,farm_id,"economics.write")
        def apply(con,scope,stamp):
            current=con.execute(f"SELECT MAX(version) AS n FROM allocation_policies WHERE {SCOPE} AND id=?",(*scope,policy_id)).fetchone()["n"]
            if current is None:
                raise DomainError(404,"POLICY_NOT_FOUND","سياسة التوزيع غير موجودة.")
            if current!=body.expected_version:
                raise DomainError(409,"VERSION_CONFLICT","تغير إصدار سياسة التوزيع.")
            return store_policy(con,scope,stamp,p,body,policy_id,current+1)
        return write(p,require_key(request),"policy."+policy_id+".version",body,"allocation.policy_recorded",apply)

    @app.get("/v1/farms/{farm_id}/cost-allocations")
    async def allocations(farm_id:str,request:Request):
        p=await authorize(request,farm_id,"economics.read")
        with db.transaction(principal=p) as con:
            scope=(p.tenant_id,p.farm_id)
            _,changed,last,contiguous=expense_history(con,scope)
            rows=con.execute(f"SELECT record_json FROM cost_allocations WHERE {SCOPE} ORDER BY id",scope)
            items=[]
            for row in rows:
                record=json.loads(row["record_json"])
                if any(source["resource_id"] in changed for source in record["sources"]):
                    record["status"]="requires_review"
                elif not contiguous:
                    record["status"]="incomplete_coverage"
                record["checked_through_sequence"]=last
                items.append(record)
            return {"items":items}

    @app.post("/v1/farms/{farm_id}/cost-allocations")
    async def allocate(farm_id:str,body:Allocate,request:Request):
        p=await authorize(request,farm_id,"economics.write")
        def apply(con,scope,stamp):
            row=con.execute(f"SELECT record_json FROM allocation_policies WHERE {SCOPE} AND id=? AND version=?",
                            (*scope,body.policy_id,body.policy_version)).fetchone()
            if not row:
                raise DomainError(404,"POLICY_NOT_FOUND","إصدار سياسة التوزيع غير موجود.")
            policy=json.loads(row["record_json"])
            parts=weights(policy)
            facts,changed,last,contiguous=expense_history(con,scope)
            if not contiguous:
                raise DomainError(409,"INCOMPLETE_COVERAGE","توجد فجوة في أحداث الإمداد المؤكدة.")
            sources=[]
            for event_id in body.source_event_ids:
                if event_id not in facts:
                    raise DomainError(404,"EXPENSE_NOT_FOUND","لا توجد واقعة تكلفة مؤكدة في هذه المزرعة.")
                event,fact,digest=facts[event_id]
                if (fact["field"] not in {"feed_expense","material_expense"} or fact["minor"]<0
                        or event["resource_id"] in changed or not timestamp(policy["period_start"])<=
                        timestamp(event["occurred_at"])<timestamp(policy["period_end"])):
                    raise DomainError(422,"INELIGIBLE_SOURCE","الواقعة خارج الفترة أو مصححة أو ليست مصروفًا مباشرًا.")
                if con.execute(f"SELECT event_id FROM allocation_sources WHERE {SCOPE} AND event_id=?",(*scope,event_id)).fetchone():
                    raise DomainError(409,"ALREADY_ALLOCATED","سبق توزيع واقعة المصروف.")
                sources.append({"event_id":event_id,"resource_id":event["resource_id"],"payload_hash":digest,
                                "expense_kind":fact["field"],"currency":fact["currency"],"amount":money(fact["minor"]),
                                "by_center":distribute(fact["minor"],parts)})
            identifier=str(uuid4())
            result={"id":identifier,"farm_id":p.farm_id,"version":1,"policy_id":body.policy_id,"policy_version":body.policy_version,
                    "period_start":policy["period_start"],"period_end":policy["period_end"],"basis":policy["basis"],
                    "sources":sources,"confirmed_through_sequence":last,"status":"allocated_as_of",
                    "recorded_at":stamp,"recorded_by":p.actor_id,"ledger_owner":"local_operational"}
            con.execute("INSERT INTO cost_allocations VALUES (?,?,?,?)",(*scope,identifier,canonical_json(result)))
            for source in sources:
                con.execute("INSERT INTO allocation_sources VALUES (?,?,?,?)",(*scope,source["event_id"],identifier))
            return result
        return write(p,require_key(request),"allocation.create",body,"allocation.recorded",apply)

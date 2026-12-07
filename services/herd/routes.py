"""One typed command registry backs direct routes and independently committed offline operations."""
from contextlib import closing
from dataclasses import dataclass
import json
import sqlite3
from urllib.parse import quote
from typing import Annotated, Callable, Literal
from uuid import UUID

from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ValidationError

from common.api import DomainError, require_key, bearer_token
from common.auth import Principal
from common.db import fingerprint
from services.herd import attachments, contracts as c, groups, identity, records, responses as out, measurements, lactations, boundaries, clinical, facilities, sharing
from services.herd.animals import _record_result, _replay, insert_animal, insert_weight
from services.herd.models import AnimalCreate, WeightCreate
from services.herd.store import SCOPE, Store, fail
from services.herd import milk_sessions, reproduction, followup, task_visibility

PREFIX = "/v1/farms/{farm_id}/"
Limit = Annotated[int, Query(ge=1,le=100)]
Offset = Annotated[int, Query(ge=0,le=10000000)]


@dataclass(frozen=True)
class Command:
    path: str
    event: str
    model: type[BaseModel]
    apply: Callable
    permission: str = "herd.write"

    @property
    def nested(self):
        return "{resource_id}" in self.path

    def endpoint(self, rid):
        if self.path=="animals":
            return "animals.create"
        if self.path=="animals/{resource_id}/weights":
            return f"animals/{rid}/weights.create"
        return self.path.replace("{resource_id}",str(rid))


COMMANDS = (
    Command("animals","animal.created",AnimalCreate,lambda s,r,b: insert_animal(s.con,s.p,b,s.now)),
    Command("animals/{resource_id}/weights","weight.recorded",WeightCreate,lambda s,r,b: insert_weight(s.con,s.p,r,b,s.now)),
    Command("animals/{resource_id}/identifiers","identifier.changed",c.IdentifierChange,identity.identifiers),
    Command("animals/{resource_id}/corrections","identity.corrected",c.Correction,identity.corrections),
    Command("animals/{resource_id}/lifecycle","lifecycle.changed",c.Lifecycle,identity.lifecycle),
    Command("groups","group.created",c.Group,groups.group),
    Command("groups/{resource_id}/moves","membership.changed",c.Move,groups.move),
    Command("groups/{resource_id}/reconcile","group.reconciled",c.Reconcile,groups.reconcile),
    Command("births","birth.recorded",c.BirthRecord,identity.births),
    Command("reproduction","reproduction.recorded",c.Reproduction,identity.reproduction),
    Command("health/records","health.recorded",c.Health,clinical.health,"health.write"),
    Command("health/withdrawal-policies","policy.recorded",c.Policy,clinical.policy,"health.write"),
    Command("milk/observations","milk.observed",c.Milk,records.milk),
    Command("milk/sessions","milk.session.recorded",c.MilkSession,milk_sessions.create),
    Command("milk/sessions/{resource_id}/dispositions","milk.disposition.recorded",c.MilkDisposition,milk_sessions.disposition),
    Command("milk/sessions/{resource_id}/corrections","milk.session.corrected",c.MilkCorrection,milk_sessions.correct),
    Command("grazing/plans","grazing.planned",c.GrazingPlan,records.grazing_plan),
    Command("grazing/assignments","pasture.assigned",c.Assignment,records.assignment),
    Command("tasks","task.planned",c.Task,records.task),
    Command("tasks/{resource_id}/executions","task.executed",c.Execution,records.execution),
    Command("follow-up/cases","follow_up.opened",c.FollowUpCreate,followup.create),
    Command("follow-up/cases/{resource_id}/outcomes","follow_up.outcome.recorded",c.FollowUpOutcome,followup.outcome),
    Command("groups/{resource_id}/sample-weights","sample.weight.recorded",c.SampleWeight,measurements.sample_weight),
    Command("milk/lactations","lactation.started",c.Lactation,lactations.start),
    Command("milk/lactations/{resource_id}/end","lactation.ended",c.EndLactation,lactations.end),
    Command("milk/lactations/{resource_id}/dry-off-plans","dry_off.planned",c.DryOffPlan,lactations.dry_off_plan),
    Command("milk/quality","milk.quality.recorded",c.Quality,lactations.quality),
    Command("boundaries","boundary.recorded",c.Boundary,boundaries.create),
    Command("boundaries/{resource_id}/versions","boundary.revised",c.BoundaryRevision,boundaries.revise),
    Command("health/withdrawal-decisions","withdrawal.reviewed",c.WithdrawalDecision,clinical.decision,"health.write"),
    Command("facilities","facility.registered",c.Facility,facilities.create),
    Command("facilities/{resource_id}/versions","facility.revised",c.FacilityRevision,facilities.revise),
    Command("housing/occupancies","housing.entered",c.Occupancy,facilities.occupancy),
    Command("housing/occupancies/{resource_id}/end","housing.left",c.OccupancyEnd,facilities.end),
    Command("watering/observations","watering.observed",c.Water,facilities.water),
    Command("grazing/contracts","grazing.contracted",c.GrazingContract,records.grazing_contract),
    Command("sharing/grants","sharing.granted",c.SharingGrant,sharing.grant,"sharing.manage"),
    Command("sharing/grants/{resource_id}/revoke","sharing.revoked",c.RevokeGrant,sharing.revoke,"sharing.manage"),
    Command("shared/tasks/{resource_id}/executions","shared_task.executed",c.Execution,records.execution,"shared.execute"),
    Command("attachments","attachment.stored",c.Attachment,attachments.upload),
)
BY_PATH = {cmd.path:cmd for cmd in COMMANDS}


def execute(db, principal, command, rid, key, raw, payload, now, attachment_dir, *, prepared=None, permissions=()):
    endpoint = command.endpoint(rid)
    request_hash = fingerprint(raw)
    store = None
    try:
        with db.transaction(principal=principal) as con:
            if command.event == "shared_task.executed":
                sharing.require_execution(Store(con,principal,now()), rid, payload.occurred_at)
            if command not in COMMANDS[:2]:
                claim = con.execute(f"SELECT actor_id,endpoint FROM core_operation_ids WHERE {SCOPE} AND operation_id=?",
                                    (principal.tenant_id,principal.farm_id,key)).fetchone()
                if claim and (claim["actor_id"],claim["endpoint"]) != (principal.actor_id,endpoint):
                    fail("idempotency_conflict","Operation identity was already used.",409)
            prior = _replay(con,principal,endpoint,key,request_hash)
            if prior is not None:
                return prior,200
            if command not in COMMANDS[:2]:
                con.execute("INSERT INTO core_operation_ids (tenant_id,farm_id,operation_id,actor_id,endpoint) VALUES (?,?,?,?,?)",
                            (principal.tenant_id,principal.farm_id,key,principal.actor_id,endpoint))
            store = Store(con,principal,now(),attachment_dir,prepared=prepared,permissions=permissions)
            result = command.apply(store,rid,payload)
            _record_result(con,principal,endpoint,key,raw,result,command.event,store.when)
        return result,201
    except BaseException:
        if store:
            for path in store.created_files:
                path.unlink(missing_ok=True)
        raise


def install_core_routes(app,db,authorize,now,attachment_dir):
    directory = attachments.directory(attachment_dir,db)
    app.state.attachment_dir = directory

    def auth(permission):
        async def current(request: Request, farm_id: str):
            return await authorize(request,farm_id,permission)
        return current

    read = auth("herd.read")

    async def current_permissions(request, principal, permissions):
        for permission in sorted(permissions):
            current = await authorize(request,principal.farm_id,permission)
            if current != principal:
                fail("authorization_changed","Authority changed during this request.",403)

    async def dispatch_command(request, principal, cmd, rid, key, raw, payload):
        permissions = {cmd.permission}
        prepared = {}
        if cmd.event == "follow_up.opened":
            category = payload.category
        elif cmd.event == "follow_up.outcome.recorded":
            with closing(db.connect(principal=principal)) as con:
                category = Store(con,principal,now()).fact("follow-up/cases",rid)["category"]
        elif cmd.event == "task.executed" or cmd.event == "attachment.stored" and payload.resource_type == "task":
            with closing(db.connect(principal=principal)) as con:
                store = Store(con,principal,now())
                task = store.fact("tasks",rid if cmd.event == "task.executed" else payload.resource_id)
                category = "clinical" if task_visibility.clinical_task(store,task) else "general"
        else:
            category = None
        if category == "clinical":
            await current_permissions(request,principal,{"health.read","health.write"})
            permissions.update({"health.read","health.write"})
        if cmd.event == "follow_up.opened" and payload.source_kind == "tracking_alert":
            await current_permissions(request,principal,{"tracking.read"})
            permissions.add("tracking.read")
            # A committed receipt is replayed only after current resource authority.
            # New external reads never run while a Core transaction is open.
            with closing(db.connect(principal=principal)) as con:
                prior = _replay(con,principal,cmd.endpoint(rid),key,fingerprint(raw))
                if prior is not None:
                    return prior,200
            client = app.state.tracking_client
            if client is None:
                fail("tracking_unavailable","The alert owner is not configured.",503)
            prepared["source_snapshot"] = await client.get_alert(bearer_token(request),principal.farm_id,payload.source_id)
            prepared["source_snapshot"]["captured_at"] = now().isoformat()
            await current_permissions(request,principal,permissions)
        if cmd.event in {"milk.observed", "milk.disposition.recorded"} and payload.health_decision_id is not None:
            health_actor = await authorize(request,principal.farm_id,"health.read")
            if (health_actor.actor_id,health_actor.tenant_id)!=(principal.actor_id,principal.tenant_id):
                fail("authorization_changed","Clinical authority changed during this request.",403)
        if cmd.event == "sharing.granted":
            # A completed grant is immutable. Authorize the caller on each attempt and
            # avoid a new external side effect or dependency on replay.
            with closing(db.connect(principal=principal)) as con:
                if payload.resource_type == "task":
                    store = Store(con,principal,now())
                    if task_visibility.clinical_task(store,store.fact("tasks",payload.resource_id)):
                        fail("clinical_task_not_shareable","Clinical follow-up tasks cannot be shared through general task grants.")
                prior = _replay(con,principal,cmd.endpoint(rid),key,fingerprint(raw))
                if prior is not None:
                    return prior,200
            farm = quote(principal.farm_id,safe="")
            member = await app.state.access_client.request("GET", f"/v1/farms/{farm}/members/{payload.grantee_id}",
                                                           token=bearer_token(request))
            if not isinstance(member,dict) or member.get("id") != payload.grantee_id or not isinstance(member.get("role"),str):
                fail("member_protocol_error","Access did not confirm the intended grantee.",503)
        return execute(db,principal,cmd,rid,key,raw,payload,now,directory,prepared=prepared,permissions=permissions)

    def add_command(cmd):
        access = auth(cmd.permission)

        async def submit(request, principal, payload, rid=None):
            data,status = await dispatch_command(request,principal,cmd,rid,require_key(request),await request.json(),payload)
            return JSONResponse(data,status_code=status)

        if cmd.nested:
            async def post(request: Request, resource_id: UUID, payload: cmd.model, principal: Annotated[Principal, Depends(access)]):
                return await submit(request,principal,payload,str(resource_id))
        else:
            async def post(request: Request, payload: cmd.model, principal: Annotated[Principal, Depends(access)]):
                return await submit(request,principal,payload)
        app.add_api_route(PREFIX+cmd.path,post,methods=["POST"],name=cmd.event,status_code=201,
                          response_model=out.OUTPUTS[cmd.path],responses={200:{"model":out.OUTPUTS[cmd.path],"description":"Original receipt replayed"}})

    for command in COMMANDS[2:]:
        add_command(command)

    def add_collection(path,kind,permission):
        access = auth(permission)
        async def listing(principal: Annotated[Principal,Depends(access)],limit: Limit=50,offset: Offset=0):
            with closing(db.connect(principal=principal)) as con:
                return {"items":Store(con,principal,now()).records(kind,limit,offset)}
        app.add_api_route(PREFIX+path,listing,methods=["GET"],name=kind+".list",
                          response_model=out.Page[out.OUTPUTS[path]],response_model_exclude_unset=True)

    for path in ("births","reproduction","health/records","health/withdrawal-policies","milk/observations","milk/sessions",
                 "grazing/plans","grazing/assignments","milk/quality","health/withdrawal-decisions","watering/observations","grazing/contracts"):
        add_collection(path,path,"health.read" if path.startswith("health/") else "herd.read")

    def add_task_collection(path):
        async def listing(request:Request,principal:Annotated[Principal,Depends(read)],
                          include_clinical:bool=False,limit:Limit=50,offset:Offset=0):
            if include_clinical:
                await current_permissions(request,principal,{"health.read"})
            with closing(db.connect(principal=principal)) as con:
                return {"items":task_visibility.collection(Store(con,principal,now()),path,limit,offset,include_clinical)}
        app.add_api_route(PREFIX+path,listing,methods=["GET"],name=path+".list",
                          response_model=out.Page[out.OUTPUTS[path]],response_model_exclude_unset=True)

    for path in ("tasks","attachments"):
        add_task_collection(path)

    sharing_manage = auth("sharing.manage")
    shared_read = auth("shared.read")

    @app.get(PREFIX+"sharing/grants",response_model=out.Page[out.Grant],response_model_exclude_unset=True)
    async def sharing_grants(principal:Annotated[Principal,Depends(sharing_manage)],limit:Limit=50,offset:Offset=0):
        with db.transaction(principal=principal) as con:
            store = Store(con,principal,now())
            return {"items":[sharing.state(store,row) for row in store.records("sharing/grants",limit,offset)]}

    @app.get(PREFIX+"shared/animals",response_model=out.Page[out.SharedAnimal])
    async def shared_animals(principal:Annotated[Principal,Depends(shared_read)],limit:Limit=50,offset:Offset=0):
        with db.transaction(principal=principal) as con:
            return {"items":sharing.visible(Store(con,principal,now()),"animal",limit,offset)}

    @app.get(PREFIX+"shared/tasks",response_model=out.Page[out.SharedTask])
    async def shared_tasks(principal:Annotated[Principal,Depends(shared_read)],limit:Limit=50,offset:Offset=0):
        with db.transaction(principal=principal) as con:
            return {"items":sharing.visible(Store(con,principal,now()),"task",limit,offset)}

    health_read = auth("health.read")

    async def case_read(request, principal, ident):
        with closing(db.connect(principal=principal)) as con:
            case = Store(con,principal,now()).fact("follow-up/cases",ident)
        if case["category"] == "clinical":
            current = await authorize(request,principal.farm_id,"health.read")
            if current != principal:
                fail("authorization_changed","Clinical authority changed during this request.",403)
        return case

    @app.get(PREFIX+"follow-up/cases",response_model=out.Page[out.FollowUpCase])
    async def follow_up_cases(request:Request,principal:Annotated[Principal,Depends(read)],
                              category:Literal["general","clinical"]="general",limit:Limit=50,offset:Offset=0):
        if category == "clinical":
            current = await authorize(request,principal.farm_id,"health.read")
            if current != principal:
                fail("authorization_changed","Clinical authority changed during this request.",403)
        with db.transaction(principal=principal) as con:
            store = Store(con,principal,now())
            rows = con.execute(f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='follow-up/cases' ORDER BY occurred_at,recorded_at,id",store.scope)
            selected = (json.loads(row["result_json"]) for row in rows)
            from itertools import islice
            items = islice((row for row in selected if row["category"] == category),offset,offset+limit)
            return {"items":[followup.state(store,row) for row in items]}

    @app.get(PREFIX+"follow-up/cases/{resource_id}",response_model=out.FollowUpCase)
    async def follow_up_case(request:Request,resource_id:UUID,principal:Annotated[Principal,Depends(read)]):
        case = await case_read(request,principal,str(resource_id))
        with db.transaction(principal=principal) as con:
            return followup.state(Store(con,principal,now()),case)

    @app.get(PREFIX+"follow-up/cases/{resource_id}/outcomes",response_model=out.Page[out.FollowUpOutcome])
    async def follow_up_outcomes(request:Request,resource_id:UUID,principal:Annotated[Principal,Depends(read)],limit:Limit=50,offset:Offset=0):
        await case_read(request,principal,str(resource_id))
        with closing(db.connect(principal=principal)) as con:
            return {"items":followup.outcomes(Store(con,principal,now()),str(resource_id))[offset:offset+limit]}

    @app.get(PREFIX+"milk/sessions/{resource_id}/reconciliation", response_model=out.MilkReconciliation)
    async def milk_reconciliation(resource_id:UUID, principal:Annotated[Principal, Depends(read)]):
        with db.transaction(principal=principal) as con:
            return milk_sessions.reconciliation(Store(con, principal, now()), str(resource_id))

    @app.get(PREFIX+"animals/{resource_id}/reproduction-summary", response_model=out.ReproductionSummary)
    async def reproduction_summary(resource_id:UUID, principal:Annotated[Principal, Depends(read)]):
        with db.transaction(principal=principal) as con:
            return reproduction.summary(Store(con, principal, now()), str(resource_id))

    @app.get(PREFIX+"health/records/{resource_id}",response_model=out.Clinical,response_model_exclude_unset=True)
    async def clinical_fact(resource_id:UUID, principal:Annotated[Principal, Depends(health_read)]):
        with closing(db.connect(principal=principal)) as con:
            return Store(con,principal,now()).fact("health/records",str(resource_id))

    @app.get(PREFIX+"facilities",response_model=out.Page[out.Facility])
    async def latest_facilities(principal:Annotated[Principal,Depends(read)],limit:Limit=50,offset:Offset=0):
        with closing(db.connect(principal=principal)) as con:
            return {"items":facilities.list_latest(Store(con,principal,now()),limit,offset)}

    @app.get(PREFIX+"facilities/{resource_id}/versions",response_model=out.Page[out.Facility])
    async def facility_history(resource_id:UUID,principal:Annotated[Principal,Depends(read)],limit:Limit=50,offset:Offset=0):
        with closing(db.connect(principal=principal)) as con:
            store = Store(con,principal,now())
            facilities.current_revision(store,str(resource_id))
            return {"items":store.records("facilities",limit,offset,str(resource_id))}

    @app.get(PREFIX+"housing/occupancies",response_model=out.Page[out.Occupancy])
    async def housing(principal:Annotated[Principal,Depends(read)],limit:Limit=50,offset:Offset=0):
        with db.transaction(principal=principal) as con:
            store = Store(con,principal,now())
            return {"items":[facilities.occupancy_state(store,row) for row in store.records("housing/occupancies",limit,offset)]}

    @app.get(PREFIX+"animals/{resource_id}/growth",response_model=out.Growth)
    async def growth(resource_id: UUID,first_weight_id:UUID,last_weight_id:UUID,principal:Annotated[Principal,Depends(read)]):
        with closing(db.connect(principal=principal)) as con:
            return measurements.growth(Store(con,principal,now()),str(resource_id),str(first_weight_id),str(last_weight_id))

    @app.get(PREFIX+"groups/{resource_id}/sample-weights",response_model=out.Page[out.SampleWeight])
    async def samples(resource_id:UUID,principal:Annotated[Principal,Depends(read)],limit:Limit=50,offset:Offset=0):
        with closing(db.connect(principal=principal)) as con:
            store = Store(con,principal,now())
            store.group(str(resource_id))
            return {"items":store.records("sample-weights",limit,offset,str(resource_id))}

    @app.get(PREFIX+"milk/lactations/{resource_id}/dry-off-plans",response_model=out.Page[out.DryOffPlan])
    async def dry_off_plans(resource_id:UUID, principal:Annotated[Principal,Depends(read)],limit:Limit=50,offset:Offset=0):
        with closing(db.connect(principal=principal)) as con:
            store = Store(con,principal,now())
            store.fact("milk/lactations",str(resource_id))
            return {"items":store.records("dry-off-plans",limit,offset,str(resource_id))}

    @app.get(PREFIX+"milk/lactations",response_model=out.Page[out.Lactation])
    async def cycles(principal:Annotated[Principal,Depends(read)],limit:Limit=50,offset:Offset=0):
        with db.transaction(principal=principal) as con:
            store = Store(con,principal,now())
            return {"items":[lactations.state(store,row) for row in store.records("milk/lactations",limit,offset)]}

    @app.get(PREFIX+"boundaries",response_model=out.Page[out.Boundary])
    async def latest_boundaries(principal:Annotated[Principal,Depends(read)],limit:Limit=50,offset:Offset=0):
        with closing(db.connect(principal=principal)) as con:
            return {"items":boundaries.list_latest(Store(con,principal,now()),limit,offset)}

    @app.get(PREFIX+"boundaries/{resource_id}/versions",response_model=out.Page[out.Boundary])
    async def boundary_history(resource_id:UUID,principal:Annotated[Principal,Depends(read)],limit:Limit=50,offset:Offset=0):
        with closing(db.connect(principal=principal)) as con:
            store = Store(con,principal,now())
            first = store.fact("boundaries",str(resource_id))
            if first["boundary_id"]!=str(resource_id):
                fail("boundary_not_found","Use the stable boundary identity.",404)
            return {"items":store.records("boundaries",limit,offset,str(resource_id))}

    @app.get(PREFIX+"boundaries/{resource_id}/at",response_model=out.Boundary)
    async def boundary_at(resource_id:UUID,at:c.Time,principal:Annotated[Principal,Depends(read)]):
        with closing(db.connect(principal=principal)) as con:
            return boundaries.at_time(Store(con,principal,now()),str(resource_id),at)

    @app.get(PREFIX+"tasks/{resource_id}/executions", response_model=out.Page[out.Execution])
    async def executions(request:Request,resource_id: UUID,principal: Annotated[Principal,Depends(read)],limit:Limit=50,offset:Offset=0):
        with closing(db.connect(principal=principal)) as con:
            store = Store(con,principal,now())
            clinical_task = task_visibility.clinical_task(store,store.fact("tasks",str(resource_id)))
        if clinical_task:
            await current_permissions(request,principal,{"health.read"})
        with closing(db.connect(principal=principal)) as con:
            s = Store(con,principal,now())
            return {"items":[{**item,"category":"clinical" if clinical_task else "general"}
                             for item in s.records("task.executions",limit,offset,str(resource_id))]}

    @app.get(PREFIX+"groups", response_model=out.Page[out.Snapshot])
    async def list_groups(principal: Annotated[Principal,Depends(read)],limit: Limit=50,offset: Offset=0):
        with db.transaction(principal=principal) as con:
            s = Store(con,principal,now())
            rows = con.execute(f"SELECT id FROM core_groups WHERE {SCOPE} ORDER BY name,id LIMIT ? OFFSET ?",(*s.scope,limit,offset))
            return {"items":[s.snapshot(row["id"],s.when) for row in rows]}

    @app.get(PREFIX+"headcount", response_model=out.Headcount)
    async def farm_headcount(principal: Annotated[Principal,Depends(read)]):
        with db.transaction(principal=principal) as con:
            return groups.headcount(Store(con,principal,now()))

    @app.get(PREFIX+"groups/{resource_id}/snapshot", response_model=out.Snapshot)
    async def snapshot(resource_id: UUID,principal: Annotated[Principal,Depends(read)],as_of:c.Time|None=None):
        with db.transaction(principal=principal) as con:
            s = Store(con,principal,now())
            s.past(as_of or s.when)
            return s.snapshot(str(resource_id),as_of or s.when)

    @app.get(PREFIX+"animals/{resource_id}/history", response_model=out.Page[out.HistoricalEvent])
    async def animal_history(resource_id: UUID,principal: Annotated[Principal,Depends(read)],limit:Limit=50,offset:Offset=0):
        with closing(db.connect(principal=principal)) as con:
            s = Store(con,principal,now())
            s.animal(str(resource_id))
            # Animal creation can occur in a birth, reconciliation, or v1 migration.
            # The registration snapshot is retained even without a standalone animal audit row.
            rows = con.execute(
                f"SELECT kind AS event_type,recorded_at,result_json,NULL AS request_json,id FROM core_facts WHERE {SCOPE} AND subject_id=? AND kind IN ('animal.registered','membership.changed') "
                f"UNION ALL SELECT event_type,recorded_at,result_json,request_json,id FROM herd_audit WHERE {SCOPE} AND resource_id=? AND event_type IN ('identity.corrected','identifier.changed','lifecycle.changed') "
                "ORDER BY recorded_at,id LIMIT ? OFFSET ?",(*s.scope,str(resource_id),*s.scope,str(resource_id),limit,offset))
            return {"items":[{"event_type":r["event_type"],"recorded_at":r["recorded_at"],
                               "result":json.loads(r["result_json"]) if r["result_json"] else {"group_id":r["id"]},
                               "request":json.loads(r["request_json"]) if r["request_json"] else None} for r in rows]}

    @app.get(PREFIX+"attachments/{resource_id}",response_class=Response,
             responses={200:{"content":{media:{"schema":{"type":"string","format":"binary"}}
             for media in ("text/plain","image/png","image/jpeg","audio/wav")}}})
    async def get_attachment(request:Request,resource_id: UUID,principal: Annotated[Principal,Depends(read)]):
        with closing(db.connect(principal=principal)) as con:
            store = Store(con,principal,now())
            clinical_attachment = task_visibility.clinical_attachment(store,store.fact("attachments",str(resource_id)))
        if clinical_attachment:
            await current_permissions(request,principal,{"health.read"})
        with closing(db.connect(principal=principal)) as con:
            meta,data = attachments.download(Store(con,principal,now(),directory,
                permissions={"health.read"} if clinical_attachment else ()),str(resource_id))
        return Response(data,media_type=meta["media_type"],headers={"Content-Disposition":"attachment",
                        "X-Content-Type-Options":"nosniff","Cache-Control":"no-store","X-Content-SHA256":meta["sha256"]})

    @app.post(PREFIX+"events:batch",response_model=out.BatchReceipt,response_model_exclude_unset=True)
    async def batch(farm_id:str,request:Request,payload:c.Batch,principal:Annotated[Principal,Depends(read)]):
        results = []
        for submitted in payload.operations:
            operation_id = submitted.operation_id if isinstance(submitted,c.BatchItem) else submitted.get("operation_id")
            try:
                item = c.BatchItem.model_validate(submitted)
                cmd = BY_PATH.get(item.kind)
                if cmd is None or bool(item.resource_id)!=cmd.nested:
                    fail("invalid_batch_target","Unknown operation or incompatible resource target.")
                current = await authorize(request,farm_id,cmd.permission)
                if (current.actor_id,current.tenant_id)!=(principal.actor_id,principal.tenant_id):
                    fail("authorization_changed","Operation authority changed during batch.",403)
                body = cmd.model.model_validate(item.payload)
                receipt,code = await dispatch_command(request,current,cmd,item.resource_id,item.operation_id,item.payload,body)
                result = {"status":"accepted","replay":code==200,"receipt":receipt}
            except ValidationError:
                result = {"status":"rejected","error":{"code":"VALIDATION_ERROR","message":"Operation payload is invalid."}}
            except (sqlite3.Error, OSError):
                result = {"status":"rejected","error":{"code":"STORAGE_UNAVAILABLE","message":"Commit was not confirmed. Retry this operation ID.","retryable":True}}
            except DomainError as exc:
                result = {"status":"conflict" if exc.status==409 else "rejected","error":{"code":exc.code,"message":exc.message}}
            results.append({"operation_id":operation_id if isinstance(operation_id,str) else None,**result})
        return {"results":results}

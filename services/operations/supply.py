"""Versioned recorded rations, measured feeding and valued stock movements."""
from contextlib import closing
from decimal import Decimal, localcontext
import json
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import Request
from pydantic import Field, StringConstraints, field_validator, model_validator
import httpx
from starlette.responses import JSONResponse

from common.api import DomainError, require_key
from common.db import canonical_json, fingerprint
from services.operations.app import (InputModel, MAX_INTEGER, append_event, earliest_birth, money_text, parse_time,
                                     quantity_mg, quantity_text, replay, save_result, scaled_decimal,
                                     valid_uuid)

Label = Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=250)]
Species = Literal["sheep","goat","cattle"]
Activity = Literal["dairy","meat","breeding","calf_rearing","fattening","maintenance","mixed"]
Unit = Literal["kg","g"]


class Component(InputModel):
    name: Label
    quantity: str
    unit: Unit

    @model_validator(mode="after")
    def valid_quantity(self):
        quantity_mg(self.quantity,self.unit)
        return self


class Analysis(InputModel):
    source: Label
    dry_matter_percent: str

    @field_validator("dry_matter_percent")
    @classmethod
    def percent(cls,value):
        if scaled_decimal(value,4,positive=False)>1000000:
            raise ValueError("Percentage exceeds 100.")
        return value


class Price(InputModel):
    amount: str
    currency: Literal["SAR","YER","USD","EUR","AED","QAR"]
    per_quantity: str
    unit: Unit
    source: Label

    @model_validator(mode="after")
    def validated_quote(self):
        scaled_decimal(self.amount,2,positive=False)
        quantity_mg(self.per_quantity,self.unit)
        return self


class Ration(InputModel):
    name: Label
    species: Species
    activity: Activity
    state: Literal["draft","approved"]
    source: Label
    components: list[Component] = Field(min_length=1,max_length=80)
    analysis: Analysis | None = None
    policy: Literal["recorded_recipe"] = "recorded_recipe"
    target: Label | None = None
    price: Price | None = None
    assigned_group_id: str | None = None
    valid_from: str | None = None
    valid_until: str | None = None

    @model_validator(mode="after")
    def valid_assignment(self):
        if self.assigned_group_id is not None:
            valid_uuid(self.assigned_group_id)
        start = parse_time(self.valid_from) if self.valid_from is not None else None
        end = parse_time(self.valid_until) if self.valid_until is not None else None
        if start is not None and end is not None and start>=end:
            raise ValueError("The validity interval must have a positive duration.")
        return self


class Revision(Ration):
    expected_version: int = Field(ge=1,le=MAX_INTEGER)


class Feeding(InputModel):
    ration_id: str
    ration_version: int = Field(ge=1,le=MAX_INTEGER)
    animal_id: str | None = None
    group_id: str | None = None
    occurred_at: str
    activity: Activity
    unit: Unit
    planned: str | None = None
    provided: str | None = None
    leftover: str | None = None
    waste: str | None = None
    interval_start: str | None = None
    interval_end: str | None = None
    feed_issue_ids: list[str] | None = Field(default=None,min_length=1,max_length=64)
    source: Label | None = None
    measurement_basis: Literal["measured_mass_balance","estimated","unknown"] = "unknown"
    coverage: Literal["complete_interval","partial","unknown"] = "unknown"

    @model_validator(mode="after")
    def inputs(self):
        parse_time(self.occurred_at)
        if bool(self.animal_id)==bool(self.group_id):
            raise ValueError("Supply exactly one animal or group.")
        valid_uuid(self.ration_id)
        valid_uuid(self.animal_id or self.group_id)
        measurements = [self.planned,self.provided,self.leftover,self.waste]
        if all(x is None for x in measurements):
            raise ValueError("At least one explicit measurement is required.")
        amounts = [scaled_decimal(x,6 if self.unit=="kg" else 3,positive=False) if x is not None
                   else None for x in measurements]
        if amounts[1] is not None and (amounts[2] or 0)+(amounts[3] or 0)>amounts[1]:
            raise ValueError("Dispositions exceed provision.")
        if (self.interval_start is None) != (self.interval_end is None):
            raise ValueError("Both observed interval bounds are required.")
        if self.interval_start is not None:
            if not parse_time(self.interval_start)<parse_time(self.interval_end)<=parse_time(self.occurred_at):
                raise ValueError("Observed interval must be positive and end by the observation.")
            if not self.source:
                raise ValueError("An observed interval requires its source.")
        if self.coverage!="unknown" and self.interval_start is None:
            raise ValueError("Coverage requires an explicit observed interval.")
        if self.measurement_basis=="measured_mass_balance" and (not self.source or any(x is None for x in measurements[1:])):
            raise ValueError("Measured mass balance requires provided, leftover, waste and their source.")
        if self.feed_issue_ids:
            if self.animal_id is None or self.interval_start is None or self.provided is None:
                raise ValueError("Linked issues require an individual, observed interval and provided mass.")
            for identifier in self.feed_issue_ids:
                valid_uuid(identifier)
            if len(set(self.feed_issue_ids))!=len(self.feed_issue_ids):
                raise ValueError("An issue cannot be linked twice.")
        return self

    def request_payload(self):
        # Preserve fingerprints of v6 requests that omitted the additive evidence.
        defaults={"interval_start":None,"interval_end":None,"feed_issue_ids":None,
                  "source":None,"measurement_basis":"unknown","coverage":"unknown"}
        return self.model_dump(exclude={key for key,value in defaults.items() if getattr(self,key)==value})


class Movement(InputModel):
    kind: Literal["return","waste","adjustment"]
    direction: Literal["increase","decrease"] | None = None
    quantity: str
    unit: Unit
    reason: Label
    expected_version: int = Field(ge=1,le=MAX_INTEGER)
    occurred_at: str
    issue_id: str | None = None
    movement_id: str | None = None

    @model_validator(mode="after")
    def input_valid(self):
        parse_time(self.occurred_at)
        quantity_mg(self.quantity,self.unit)
        if self.issue_id:
            valid_uuid(self.issue_id)
        if self.movement_id:
            valid_uuid(self.movement_id)
        if (self.kind=="return") != bool(self.issue_id):
            raise ValueError("A return must identify its original issue.")
        if self.kind=="adjustment" and self.direction is None:
            raise ValueError("An adjustment requires an explicit direction.")
        if self.kind!="adjustment" and self.direction is not None:
            raise ValueError("Only adjustments specify direction.")
        if (self.kind=="adjustment" and self.direction=="increase") != bool(self.movement_id):
            raise ValueError("A positive correction requires a previously recorded stock loss.")
        return self


def returned_totals(con,p,issue_id):
    rows = con.execute("SELECT quantity_delta_mg,cost_delta_minor FROM supply_movements "
                       "WHERE tenant_id=? AND farm_id=? AND issue_id=?",
                       (p.tenant_id,p.farm_id,issue_id)).fetchall()
    return sum(r["quantity_delta_mg"] for r in rows), sum(r["cost_delta_minor"] for r in rows)


async def snapshot(client,token,p,group_id,as_of):
    if hasattr(client,"get_group_snapshot"):
        data = await client.get_group_snapshot(token,p.farm_id,group_id,as_of)
    else:
        path = f'/v1/farms/{quote(p.farm_id,safe="")}/groups/{quote(group_id,safe="")}/snapshot'
        try:
            async with httpx.AsyncClient(base_url=client.base_url,transport=client.transport,
                                         trust_env=False,follow_redirects=False,timeout=client.timeout) as remote:
                r = await remote.get(path,params={"as_of":as_of},headers={"Authorization":"Bearer "+token})
                if r.status_code in {401,403,404}:
                    raise DomainError(r.status_code,"GROUP_UNAVAILABLE","المجموعة غير متاحة.")
                r.raise_for_status()
                data = r.json()
        except (httpx.HTTPError,ValueError) as exc:
            raise DomainError(503,"HERD_UNAVAILABLE","تعذرت قراءة سجل المجموعة.") from exc
    try:
        if (data["group_id"]!=group_id or data["source"]!="livestock-core"
                or parse_time(data["as_of"])!=parse_time(as_of)
                or parse_time(data["observed_at"])>parse_time(as_of)
                or type(data["version"]) is not int or data["version"]<1
                or type(data["complete"]) is not bool or data["species"] not in {"goat","sheep","cattle"}):
            raise ValueError
        if data["complete"]:
            counts = [data[k] for k in ("identified_headcount","counted_headcount","total_headcount")]
            if (any(type(n) is not int or n<0 for n in counts) or counts[0]+counts[1]!=counts[2]
                    or not isinstance(data["animal_ids"],list) or len(set(data["animal_ids"]))!=counts[0]):
                raise ValueError
    except (ValueError,TypeError,KeyError) as exc:
        raise DomainError(503,"HERD_PROTOCOL_ERROR","بيانات سجل المجموعة غير متطابقة.") from exc
    # Retain exactly the denominator and provenance needed for a historical feeding receipt.
    return {k:data.get(k) for k in ("group_id","species","as_of","observed_at","version","complete",
                                    "source","identified_headcount","counted_headcount","total_headcount")}


def decimal_text(value):
    return format(value,"f").rstrip("0").rstrip(".") if "." in format(value,"f") else format(value,"f")


def public_material_facts(event_type, facts):
    # Only stock provenance and valuation belong in generic Supply events.
    if event_type in {"material.reconciliation_requested","material.reconciliation_corrected"}:
        fields = ("id","version","farm_id","lot_id","from_location","status","previous_version")
    elif event_type == "material.movement_recorded":
        fields = ("id","version","farm_id","lot_id","lot_version","kind","material_kind","from_location",
                  "to_location","quantity","unit","occurred_at","cost","currency")
    else:
        return facts
    record = facts.get("record",{})
    return {"record":{field:record[field] for field in fields if field in record}}


def public_outbox_item(item):
    envelope = item["envelope"]
    safe = public_material_facts(envelope["event_type"],envelope["payload"])
    if safe == envelope["payload"]:
        return item
    # The receipt/hash still attest the stored original, including for old rows.
    return dict(item,envelope=dict(envelope,payload=safe),payload_redacted=True)


def install(app, db, authorize, herd_client, current_time):
    def write(p,key,endpoint,body,action):
        payload = body.request_payload() if isinstance(body,Feeding) else body.model_dump()
        digest = fingerprint(payload)
        with db.transaction(principal=p) as con:
            previous = replay(con,p,endpoint,key,digest)
            if previous is not None:
                return JSONResponse(previous,status_code=200)
            recorded = current_time().isoformat()
            result, event_type = action(con,recorded)
            facts = public_material_facts(event_type,{"input":payload,"record":result})
            append_event(con,p,event_type,result["id"],recorded,facts,key)
            save_result(con,p,endpoint,key,digest,result,recorded)
        return JSONResponse(result,status_code=201)

    def prior(p,key,endpoint,body):
        with closing(db.connect(principal=p)) as con:
            payload=body.request_payload() if isinstance(body,Feeding) else body.model_dump()
            return replay(con,p,endpoint,key,fingerprint(payload))

    def approval_authority(p,body):
        if body.state=="approved" and p.role not in {"owner","manager","nutritionist"}:
            raise DomainError(403,"APPROVAL_REQUIRED","يلزم دور مخول لاعتماد العليقة.")

    async def assignment(token,p,body):
        if body.assigned_group_id is None:
            return None
        as_of = current_time()
        if body.valid_from:
            as_of = min(as_of,parse_time(body.valid_from))
        source = await snapshot(herd_client,token,p,body.assigned_group_id,as_of.isoformat())
        if source["species"]!=body.species:
            raise DomainError(422,"RATION_NOT_QUALIFIED","نوع المجموعة يخالف نوع العليقة.")
        return source

    def store_ration(con,p,body,identifier,version,recorded,source):
        record = dict(body.model_dump(exclude={"expected_version"}),id=identifier,farm_id=p.farm_id,version=version,
                      assignment_snapshot=source,approved_by=p.actor_id if body.state=="approved" else None,
                      recorded_at=recorded,recorded_by=p.actor_id)
        con.execute("INSERT INTO ration_versions VALUES (?,?,?,?,?)",
                    (p.tenant_id,p.farm_id,identifier,version,canonical_json(record)))
        return record,"ration.version_recorded"

    @app.post("/v1/farms/{farm_id}/rations")
    async def create_ration(farm_id:str,body:Ration,request:Request):
        token,p = await authorize(request,farm_id,"operations.write")
        approval_authority(p,body)
        key,endpoint = require_key(request),"ration.create"
        old = prior(p,key,endpoint,body)
        if old is not None:
            return JSONResponse(old)
        source = await assignment(token,p,body)
        return write(p,key,endpoint,body,lambda con,stamp:store_ration(con,p,body,str(uuid4()),1,stamp,source))

    @app.post("/v1/farms/{farm_id}/rations/{ration_id}/versions")
    async def revise(farm_id:str,ration_id:str,body:Revision,request:Request):
        token,p = await authorize(request,farm_id,"operations.write")
        approval_authority(p,body)
        key,endpoint = require_key(request),"ration."+ration_id+".revise"
        old = prior(p,key,endpoint,body)
        if old is not None:
            return JSONResponse(old)
        source = await assignment(token,p,body)
        def apply(con,stamp):
            row = con.execute("SELECT MAX(version) AS n FROM ration_versions WHERE tenant_id=? "
                              "AND farm_id=? AND id=?",(p.tenant_id,p.farm_id,ration_id)).fetchone()
            if row["n"] is None:
                raise DomainError(404,"RATION_NOT_FOUND","العليقة غير موجودة.")
            if row["n"]!=body.expected_version:
                raise DomainError(409,"VERSION_CONFLICT","تغير إصدار العليقة.")
            return store_ration(con,p,body,ration_id,row["n"]+1,stamp,source)
        return write(p,key,endpoint,body,apply)

    def records(p,table,order):
        with closing(db.connect(principal=p)) as con:
            rows = con.execute(f"SELECT record_json FROM {table} WHERE tenant_id=? AND farm_id=? ORDER BY {order}",
                               (p.tenant_id,p.farm_id)).fetchall()
        return {"items":[json.loads(row["record_json"]) for row in rows]}

    @app.get("/v1/farms/{farm_id}/rations")
    async def rations(farm_id:str,request:Request):
        _,p = await authorize(request,farm_id,"operations.read")
        return records(p,"ration_versions","id,version")

    @app.get("/v1/farms/{farm_id}/feedings")
    async def feedings(farm_id:str,request:Request):
        _,p = await authorize(request,farm_id,"operations.read")
        return records(p,"feedings","id")

    @app.post("/v1/farms/{farm_id}/feedings")
    async def feed(farm_id:str,body:Feeding,request:Request):
        token,p = await authorize(request,farm_id,"operations.write")
        key,endpoint = require_key(request),"feeding.record"
        old = prior(p,key,endpoint,body)
        if old is not None:
            return JSONResponse(old)
        with closing(db.connect(principal=p)) as con:
            row = con.execute("SELECT record_json FROM ration_versions WHERE tenant_id=? AND farm_id=? "
                              "AND id=? AND version=?",(p.tenant_id,p.farm_id,body.ration_id,body.ration_version)).fetchone()
        if row is None:
            raise DomainError(404,"RATION_NOT_FOUND","إصدار العليقة غير موجود.")
        ration = json.loads(row["record_json"])
        when = parse_time(body.occurred_at)
        if ((ration.get("valid_from") and when<parse_time(ration["valid_from"]))
                or (ration.get("valid_until") and when>=parse_time(ration["valid_until"]))
                or (ration.get("assigned_group_id") and body.group_id!=ration["assigned_group_id"])):
            raise DomainError(422,"RATION_ASSIGNMENT_MISMATCH","تاريخ التغذية أو مجموعتها خارج إسناد العليقة.")
        if body.interval_start and ((ration.get("valid_from") and parse_time(body.interval_start)<parse_time(ration["valid_from"]))
                or (ration.get("valid_until") and parse_time(body.interval_end)>parse_time(ration["valid_until"]))):
            raise DomainError(422,"RATION_INTERVAL_MISMATCH","فترة قياس التغذية تتجاوز صلاحية إصدار العليقة.")
        group = None
        if body.group_id:
            group = await snapshot(herd_client,token,p,body.group_id,body.occurred_at)
            species = group["species"]
            count = group["total_headcount"] if group["complete"] else None
        else:
            animal = await herd_client.get_animal(token,p.farm_id,body.animal_id)
            if animal.get("id")!=body.animal_id or animal.get("farm_id")!=p.farm_id:
                raise DomainError(503,"HERD_PROTOCOL_ERROR","تعذر مطابقة هوية الحيوان.")
            birth = earliest_birth(animal)
            if birth is not None and when.date() < birth:
                raise DomainError(422,"FEEDING_BEFORE_BIRTH","وقت التغذية يسبق تاريخ ميلاد الحيوان الممكن.")
            species,count = animal.get("species"),1
        if (ration["species"]!=species or ration["activity"]!=body.activity or ration["state"]!="approved"):
            raise DomainError(422,"RATION_NOT_QUALIFIED","العليقة غير معتمدة لهذا النوع والنشاط.")
        def apply(con,stamp):
            if parse_time(body.occurred_at)>parse_time(stamp):
                raise DomainError(422,"FUTURE_FEEDING","لا يمكن تسجيل قياس مستقبلي.")
            from services.operations.production import linked_issues
            linked=linked_issues(con,p,body)
            consumed = dm = per_head = None
            if all(x is not None for x in (body.provided,body.leftover,body.waste)):
                scale = 6 if body.unit=="kg" else 3
                provision,left,waste = [scaled_decimal(x,scale,positive=False)
                                        for x in (body.provided,body.leftover,body.waste)]
                consumed = quantity_text(provision-left-waste)
                if ration["analysis"]:
                    dm = decimal_text(Decimal(consumed)*Decimal(ration["analysis"]["dry_matter_percent"])/100)
                if count:
                    with localcontext() as ctx:
                        ctx.prec = 48
                        per_head = decimal_text((Decimal(consumed)/count).quantize(Decimal("0.000000001")))
            record = dict(body.model_dump(),id=str(uuid4()),farm_id=p.farm_id,version=1,species=species,consumed_kg=consumed,
                          consumed_dm_kg=dm,consumed_per_head_kg=per_head,group_snapshot=group,
                          linked_issue_snapshots=linked,consumption_basis=body.measurement_basis,
                          recorded_at=stamp,recorded_by=p.actor_id)
            con.execute("INSERT INTO feedings VALUES (?,?,?,?)",(p.tenant_id,p.farm_id,record["id"],canonical_json(record)))
            return record,"feeding.recorded"
        return write(p,key,endpoint,body,apply)

    @app.post("/v1/farms/{farm_id}/feed-lots/{lot_id}/movements")
    async def movement(farm_id:str,lot_id:str,body:Movement,request:Request):
        _,p = await authorize(request,farm_id,"operations.write")
        scope = (p.tenant_id,p.farm_id)
        def apply(con,stamp):
            lot = con.execute("SELECT * FROM feed_lots WHERE tenant_id=? AND farm_id=? AND id=?",(*scope,lot_id)).fetchone()
            if lot is None:
                raise DomainError(404,"FEED_LOT_NOT_FOUND","دفعة العلف غير موجودة.")
            if lot["version"]!=body.expected_version:
                raise DomainError(409,"VERSION_CONFLICT","تغير إصدار دفعة العلف.")
            when = parse_time(body.occurred_at)
            if not parse_time(lot["received_at"])<=when<=parse_time(stamp):
                raise DomainError(422,"INVALID_MOVEMENT_TIME","وقت الحركة خارج فترة الدفعة.")
            quantity = quantity_mg(body.quantity,body.unit)
            increase = body.kind=="return" or body.direction=="increase"
            pool, value = lot["remaining_quantity_mg"],lot["remaining_cost_minor"]
            if body.issue_id:
                issue = con.execute("SELECT * FROM feed_issues WHERE tenant_id=? AND farm_id=? AND lot_id=? AND id=?",
                                    (*scope,lot_id,body.issue_id)).fetchone()
                if not issue:
                    raise DomainError(404,"FEED_ISSUE_NOT_FOUND","الصرف الأصلي غير موجود.")
                if issue["state"]!="active" or when<parse_time(issue["occurred_at"]):
                    raise DomainError(409,"INVALID_RETURN","لا يمكن رد هذه الكمية إلى الدفعة.")
                returned,returned_cost = returned_totals(con,p,body.issue_id)
                pool,value = issue["quantity_mg"]-returned,issue["cost_minor"]-returned_cost
            if body.movement_id:
                origin = con.execute("SELECT * FROM supply_movements WHERE tenant_id=? AND farm_id=? AND lot_id=? "
                                     "AND id=? AND quantity_delta_mg<0",(*scope,lot_id,body.movement_id)).fetchone()
                if origin is None:
                    raise DomainError(404,"MOVEMENT_NOT_FOUND","حركة الخصم غير موجودة.")
                if when<parse_time(json.loads(origin["record_json"])["occurred_at"]):
                    raise DomainError(422,"INVALID_MOVEMENT_TIME","التصحيح يسبق الحركة.")
                offsets = con.execute("SELECT quantity_delta_mg,cost_delta_minor FROM supply_movements "
                                      "WHERE tenant_id=? AND farm_id=? AND lot_id=? AND movement_id=?",
                                      (*scope,lot_id,body.movement_id)).fetchall()
                pool = -origin["quantity_delta_mg"]-sum(x["quantity_delta_mg"] for x in offsets)
                value = -origin["cost_delta_minor"]-sum(x["cost_delta_minor"] for x in offsets)
            if quantity>pool:
                raise DomainError(409,"INSUFFICIENT_STOCK","الحركة تتجاوز الرصيد المتاح.")
            cost = (2*value*quantity+pool)//(2*pool)
            sign = 1 if increase else -1
            con.execute("UPDATE feed_lots SET remaining_quantity_mg=remaining_quantity_mg+?, "
                        "remaining_cost_minor=remaining_cost_minor+?,version=version+1 WHERE tenant_id=? AND farm_id=? AND id=?",
                        (sign*quantity,sign*cost,*scope,lot_id))
            if body.issue_id:
                con.execute("UPDATE feed_issues SET version=version+1 WHERE tenant_id=? AND farm_id=? AND id=?",
                            (*scope,body.issue_id))
            record = dict(body.model_dump(),id=str(uuid4()),farm_id=p.farm_id,lot_id=lot_id,lot_version=lot["version"]+1,
                          version=1,stock_direction="increase" if increase else "decrease",
                          quantity_kg=quantity_text(quantity),cost=money_text(cost),currency=lot["currency"],
                          recorded_at=stamp,recorded_by=p.actor_id)
            con.execute("INSERT INTO supply_movements VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (*scope,record["id"],lot_id,body.issue_id,body.movement_id,body.kind,
                         sign*quantity,sign*cost,lot["currency"],canonical_json(record)))
            return record,"stock.movement_recorded"
        return write(p,require_key(request),"lot."+lot_id+".movement",body,apply)

    from services.operations.materials import install as install_materials
    install_materials(app,db,authorize,herd_client,write)
    from services.operations.production import install as install_production
    install_production(app,db,authorize,current_time)

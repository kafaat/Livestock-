"""Location-level material stock and explicit reconciliation with Core administration."""
from contextlib import closing
import json
from typing import Literal
from urllib.parse import quote
from uuid import uuid4

import httpx
from fastapi import Request
from pydantic import Field, model_validator
from starlette.responses import JSONResponse

from common.api import DomainError, require_key
from common.db import canonical_json, fingerprint
from services.operations.app import InputModel, money_text, parse_time, quantity_text, replay, scaled_decimal, valid_uuid
from services.operations.supply import Label, public_material_facts

Unit = Literal["mL","L","g","kg","mg","tablet","unit"]
SCOPE = "tenant_id=? AND farm_id=?"


class MaterialLot(InputModel):
    kind: Literal["material","medication"]
    product: Label
    batch_ref: Label
    supplier_ref: Label
    source: Label
    location: Label
    received_at: str
    quantity: str
    unit: Unit
    total_cost: str
    currency: Literal["SAR","YER","USD","EUR","AED","QAR"]
    reorder_at: str | None = None

    @model_validator(mode="after")
    def numbers(self):
        parse_time(self.received_at)
        scaled_decimal(self.quantity,6,positive=True)
        scaled_decimal(self.total_cost,2,positive=False)
        if self.reorder_at is not None:
            scaled_decimal(self.reorder_at,6,positive=False)
        return self


class MaterialMovement(InputModel):
    kind: Literal["transfer","issue","waste"]
    from_location: Label
    to_location: Label | None = None
    quantity: str
    unit: Unit
    expected_version: int = Field(ge=1,le=2**63-1)
    occurred_at: str
    reason: Label

    @model_validator(mode="after")
    def valid_move(self):
        parse_time(self.occurred_at)
        scaled_decimal(self.quantity,6,positive=True)
        if (self.kind=="transfer") != (self.to_location is not None) or self.to_location==self.from_location:
            raise ValueError("A transfer needs two distinct locations.")
        return self


class Reconcile(InputModel):
    lot_id: str
    administration_id: str
    from_location: Label
    reason: Label

    @model_validator(mode="after")
    def references(self):
        valid_uuid(self.lot_id)
        valid_uuid(self.administration_id)
        return self


class Resolve(InputModel):
    expected_version: int = Field(ge=1,le=2**63-1)


def fail(status,code,message):
    raise DomainError(status,code,message)


class ReconcileCorrection(Reconcile):
    expected_version:int=Field(ge=1,le=2**63-1)


async def health_record(client,token,p,identifier):
    if hasattr(client,"get_health_record"):
        data=await client.get_health_record(token,p.farm_id,identifier)
    else:
        path=f"/v1/farms/{quote(p.farm_id,safe='')}/health/records/{quote(identifier,safe='')}"
        try:
            async with httpx.AsyncClient(base_url=client.base_url,transport=client.transport,
                                         trust_env=False,follow_redirects=False,timeout=client.timeout) as req:
                r=await req.get(path,headers={"Authorization":"Bearer "+token})
                if r.status_code in {401,403,404}:
                    fail(r.status_code,"CLINICAL_UNAVAILABLE","السجل السريري غير متاح في هذه المزرعة.")
                r.raise_for_status()
                data=r.json()
        except (ValueError,httpx.HTTPError,AttributeError) as exc:
            raise DomainError(503,"CLINICAL_UNAVAILABLE","تعذرت قراءة سجل الإعطاء. يبقى الربط معلقًا.") from exc
    if not isinstance(data,dict) or data.get("id")!=identifier or data.get("farm_id")!=p.farm_id:
        fail(503,"CLINICAL_PROTOCOL_ERROR","مرجع الإعطاء غير متطابق.")
    return data


def install(app,db,authorize,core,write):
    def lot_row(con,p,identifier):
        row=con.execute(f"SELECT * FROM material_lots WHERE {SCOPE} AND id=?",
                        (p.tenant_id,p.farm_id,identifier)).fetchone()
        if row is None:
            fail(404,"MATERIAL_LOT_NOT_FOUND","دفعة المادة غير موجودة.")
        return row,json.loads(row["record_json"])

    def stock(con,p,row):
        record=json.loads(row["record_json"])
        rows=con.execute(f"SELECT * FROM material_balances WHERE {SCOPE} AND lot_id=? ORDER BY location",
                         (p.tenant_id,p.farm_id,row["id"])).fetchall()
        total=sum(b["quantity_micro"] for b in rows)
        threshold=record["reorder_at"]
        status="unknown" if threshold is None else ("at_or_below" if total<=scaled_decimal(threshold,6,positive=False) else "above")
        return dict(record,version=row["version"],remaining_quantity=quantity_text(total),
                    remaining_cost=money_text(sum(b["cost_minor"] for b in rows)),reorder_status=status,
                    locations=[{"location":b["location"],"quantity":quantity_text(b["quantity_micro"]),
                                "cost":money_text(b["cost_minor"])} for b in rows])

    @app.get("/v1/farms/{farm_id}/material-lots")
    async def list_lots(farm_id:str,request:Request):
        _,p=await authorize(request,farm_id,"operations.read")
        with db.transaction(principal=p) as con:
            return {"items":[stock(con,p,row) for row in con.execute(f"SELECT * FROM material_lots WHERE {SCOPE} ORDER BY id",
                                                                      (p.tenant_id,p.farm_id)).fetchall()]}

    @app.post("/v1/farms/{farm_id}/material-lots")
    async def receipt(farm_id:str,body:MaterialLot,request:Request):
        _,p=await authorize(request,farm_id,"operations.write")
        def apply(con,stamp):
            if parse_time(body.received_at)>parse_time(stamp):
                fail(422,"FUTURE_RECEIPT","تاريخ الاستلام في المستقبل.")
            record=dict(body.model_dump(),id=str(uuid4()),farm_id=p.farm_id,version=1,recorded_at=stamp,recorded_by=p.actor_id)
            scope=(p.tenant_id,p.farm_id)
            con.execute("INSERT INTO material_lots VALUES (?,?,?,?,?)",(*scope,record["id"],1,canonical_json(record)))
            con.execute("INSERT INTO material_balances VALUES (?,?,?,?,?,?)",(*scope,record["id"],body.location,
                        scaled_decimal(body.quantity,6,positive=True),scaled_decimal(body.total_cost,2,positive=False)))
            return record,"material_lot.received"
        return write(p,require_key(request),"material.receipt",body,apply)

    def movement_cost(con,scope,lot_id,body,quantity):
        """Price at occurrence and preserve every later immutable stock posting."""
        locations = {body.from_location}
        if body.to_location is not None:
            locations.add(body.to_location)
        balances = {loc:[0,0] for loc in locations}
        for row in con.execute(f"SELECT location,quantity_micro,cost_minor FROM material_balances WHERE {SCOPE} AND lot_id=?",
                               (*scope,lot_id)):
            if row["location"] in balances:
                balances[row["location"]] = [row["quantity_micro"],row["cost_minor"]]
        when = parse_time(body.occurred_at)
        later = []
        for row in con.execute(f"SELECT record_json FROM material_movements WHERE {SCOPE} AND lot_id=?",(*scope,lot_id)):
            move = json.loads(row["record_json"])
            occurred = parse_time(move["occurred_at"])
            if occurred > when and (move["from_location"] in locations or move["to_location"] in locations):
                later.append((occurred,move["lot_version"],move["from_location"],move["to_location"],
                              scaled_decimal(move["quantity"],6,positive=True),scaled_decimal(move["cost"],2,positive=False)))
        def post(origin,destination,amount,value):
            if origin in balances:
                balances[origin][0] -= amount
                balances[origin][1] -= value
            if destination in balances:
                balances[destination][0] += amount
                balances[destination][1] += value
        def price(location,amount):
            pool,value = balances[location]
            if amount > pool:
                fail(409,"INSUFFICIENT_STOCK","الرصيد في الموقع غير كافٍ عند وقت الحركة.")
            return (2*value*amount+pool)//(2*pool)
        # Reconstruct the affected locations immediately before this posting.
        for _,_,origin,destination,amount,value in later:
            post(destination,origin,amount,value)
        cost = price(body.from_location,quantity)
        post(body.from_location,body.to_location,quantity,cost)
        for _,_,origin,destination,amount,value in sorted(later):
            if origin in locations and price(origin,amount) != value:
                fail(409,"LATER_VALUATION_CONFLICT","تتعارض الحركة مع قيمة حركة لاحقة مسجلة.")
            post(origin,destination,amount,value)
        return cost

    def apply_move(con,p,identifier,body,stamp,*,admin=None):
        row,lot=lot_row(con,p,identifier)
        if row["version"]!=body.expected_version:
            fail(409,"VERSION_CONFLICT","تغير إصدار رصيد المادة.")
        if lot["kind"]=="medication" and body.kind=="issue" and admin is None:
            fail(422,"ADMINISTRATION_REQUIRED","يحتاج صرف الدواء إلى مطابقة واقعة إعطاء فعلية.")
        if lot["unit"]!=body.unit or not parse_time(lot["received_at"])<=parse_time(body.occurred_at)<=parse_time(stamp):
            fail(422,"MATERIAL_MISMATCH","الوحدة أو التاريخ لا يطابق دفعة المادة.")
        scope=(p.tenant_id,p.farm_id)
        quantity=scaled_decimal(body.quantity,6,positive=True)
        cost=movement_cost(con,scope,identifier,body,quantity)
        con.execute("UPDATE material_balances SET quantity_micro=quantity_micro-?,cost_minor=cost_minor-? "
                    f"WHERE {SCOPE} AND lot_id=? AND location=?",(quantity,cost,*scope,identifier,body.from_location))
        if body.kind=="transfer":
            con.execute("INSERT INTO material_balances VALUES (?,?,?,?,?,?) ON CONFLICT(tenant_id,farm_id,lot_id,location) "
                        "DO UPDATE SET quantity_micro=material_balances.quantity_micro+excluded.quantity_micro,"
                        "cost_minor=material_balances.cost_minor+excluded.cost_minor",(*scope,identifier,body.to_location,quantity,cost))
        con.execute(f"UPDATE material_lots SET version=version+1 WHERE {SCOPE} AND id=?",(*scope,identifier))
        record=dict(body.model_dump(),id=str(uuid4()),farm_id=p.farm_id,version=1,lot_id=identifier,lot_version=row["version"]+1,
                    material_kind=lot["kind"],cost=money_text(cost),currency=lot["currency"],
                    recorded_at=stamp,recorded_by=p.actor_id,administration_id=admin["id"] if admin else None,
                    administration_version=admin["version"] if admin else None)
        con.execute("INSERT INTO material_movements VALUES (?,?,?,?,?,?)",(*scope,record["id"],identifier,stamp,canonical_json(record)))
        return record,"material.movement_recorded"

    @app.get("/v1/farms/{farm_id}/material-lots/{lot_id}/movements")
    async def movements(farm_id:str,lot_id:str,request:Request):
        _,p=await authorize(request,farm_id,"operations.read")
        with closing(db.connect(principal=p)) as con:
            lot_row(con,p,lot_id)
            rows=con.execute(f"SELECT record_json FROM material_movements WHERE {SCOPE} AND lot_id=? ORDER BY recorded_at,id",
                             (p.tenant_id,p.farm_id,lot_id)).fetchall()
            items = [json.loads(r["record_json"]) for r in rows]
            return {"items":[public_material_facts("material.movement_recorded",{"record":r})["record"]
                             if r.get("material_kind")=="medication" or r.get("administration_id") else r
                             for r in items]}

    @app.post("/v1/farms/{farm_id}/material-lots/{lot_id}/movements")
    async def move(farm_id:str,lot_id:str,body:MaterialMovement,request:Request):
        _,p=await authorize(request,farm_id,"operations.write")
        return write(p,require_key(request),"material."+lot_id+".movement",body,
                     lambda con,stamp:apply_move(con,p,lot_id,body,stamp))

    async def clinical_authority(request,farm,permission):
        token,p=await authorize(request,farm,permission)
        _,clinical=await authorize(request,farm,"health.read")
        if clinical.tenant_id!=p.tenant_id or clinical.actor_id!=p.actor_id:
            fail(403,"AUTHORITY_CHANGED","تغير نطاق الجلسة.")
        return token,p

    def intent(con,p,rid):
        row=con.execute(f"SELECT * FROM material_reconciliations WHERE {SCOPE} AND id=?",
                        (p.tenant_id,p.farm_id,rid)).fetchone()
        if row is None:
            fail(404,"RECONCILIATION_NOT_FOUND","طلب المطابقة غير موجود.")
        if row["movement_id"]:
            fail(409,"ALREADY_RECONCILED","جرى ربط الإعطاء بحركة صرف.")
        return json.loads(row["record_json"])

    @app.get("/v1/farms/{farm_id}/material-reconciliations")
    async def reconciliations(farm_id:str,request:Request):
        _,p=await clinical_authority(request,farm_id,"operations.read")
        with closing(db.connect(principal=p)) as con:
            rows=con.execute(f"SELECT * FROM material_reconciliations WHERE {SCOPE} ORDER BY id",(p.tenant_id,p.farm_id)).fetchall()
            return {"items":[dict(json.loads(r["record_json"]),status="reconciled" if r["movement_id"] else "pending",
                                  movement_id=r["movement_id"]) for r in rows]}

    @app.post("/v1/farms/{farm_id}/material-reconciliations")
    async def request_link(farm_id:str,body:Reconcile,request:Request):
        _,p=await clinical_authority(request,farm_id,"operations.write")
        def apply(con,stamp):
            _,lot=lot_row(con,p,body.lot_id)
            if lot["kind"]!="medication":
                fail(422,"MEDICATION_REQUIRED","تتطلب المطابقة دفعة دواء.")
            scope=(p.tenant_id,p.farm_id)
            if con.execute(f"SELECT id FROM material_reconciliations WHERE {SCOPE} AND administration_id=?",
                           (*scope,body.administration_id)).fetchone():
                fail(409,"DUPLICATE_RECONCILIATION","يوجد طلب مطابقة لهذا الإعطاء.")
            record=dict(body.model_dump(),id=str(uuid4()),farm_id=p.farm_id,status="pending",version=1,recorded_at=stamp,recorded_by=p.actor_id)
            con.execute("INSERT INTO material_reconciliations VALUES (?,?,?,?,?,?,?)",(*scope,record["id"],body.lot_id,
                        body.administration_id,None,canonical_json(record)))
            return record,"material.reconciliation_requested"
        return write(p,require_key(request),"material.reconciliation",body,apply)

    @app.post("/v1/farms/{farm_id}/material-reconciliations/{reconciliation_id}/corrections")
    async def correct(farm_id:str,reconciliation_id:str,body:ReconcileCorrection,request:Request):
        _,p=await clinical_authority(request,farm_id,"operations.write")
        def apply(con,stamp):
            current=intent(con,p,reconciliation_id)
            if current["version"]!=body.expected_version:
                fail(409,"VERSION_CONFLICT","تغير إصدار طلب المطابقة.")
            _,lot=lot_row(con,p,body.lot_id)
            if lot["kind"]!="medication":
                fail(422,"MEDICATION_REQUIRED","تتطلب المطابقة دفعة دواء.")
            scope=(p.tenant_id,p.farm_id)
            if con.execute(f"SELECT id FROM material_reconciliations WHERE {SCOPE} AND administration_id=? AND id<>?",
                           (*scope,body.administration_id,reconciliation_id)).fetchone():
                fail(409,"DUPLICATE_RECONCILIATION","يوجد طلب مطابقة لهذا الإعطاء.")
            result=dict(body.model_dump(exclude={"expected_version"}),id=reconciliation_id,farm_id=p.farm_id,status="pending",
                        previous_version=current["version"],version=current["version"]+1,recorded_at=stamp,recorded_by=p.actor_id)
            con.execute(f"UPDATE material_reconciliations SET lot_id=?,administration_id=?,record_json=? WHERE {SCOPE} AND id=?",
                        (body.lot_id,body.administration_id,canonical_json(result),*scope,reconciliation_id))
            return result,"material.reconciliation_corrected"
        return write(p,require_key(request),"material.correct."+reconciliation_id,body,apply)

    @app.post("/v1/farms/{farm_id}/material-reconciliations/{reconciliation_id}/resolve")
    async def resolve(farm_id:str,reconciliation_id:str,body:Resolve,request:Request):
        token,p=await clinical_authority(request,farm_id,"operations.write")
        key=require_key(request)
        endpoint="material.resolve."+reconciliation_id
        with closing(db.connect(principal=p)) as con:
            previous=replay(con,p,endpoint,key,fingerprint(body.model_dump()))
            if previous is not None:
                return JSONResponse(previous)
            pending=intent(con,p,reconciliation_id)
        admin=await health_record(core,token,p,pending["administration_id"])
        def apply(con,stamp):
            item=intent(con,p,reconciliation_id)
            if item["version"]!=pending["version"] or item["administration_id"]!=admin["id"]:
                fail(409,"RECONCILIATION_CHANGED","تغير طلب المطابقة أثناء قراءة الإعطاء.")
            _,lot=lot_row(con,p,item["lot_id"])
            if (admin.get("kind") not in {"administration","vaccination"} or admin.get("product")!=lot["product"]
                    or admin.get("product_lot_ref")!=item["lot_id"] or admin.get("unit")!=lot["unit"]
                    or type(admin.get("version")) is not int or admin["version"]<1):
                fail(422,"ADMINISTRATION_MISMATCH","يلزم إعطاء فعلي مطابق للمنتج والدفعة والوحدة.")
            try:
                movement=MaterialMovement(kind="issue",from_location=item["from_location"],quantity=admin["quantity"],
                                          unit=admin["unit"],expected_version=body.expected_version,
                                          occurred_at=admin["occurred_at"],reason=item["reason"])
            except (ValueError,TypeError,KeyError):
                fail(422,"ADMINISTRATION_INCOMPLETE","دليل الكمية أو التاريخ غير مكتمل.")
            record,event=apply_move(con,p,item["lot_id"],movement,stamp,admin=admin)
            con.execute(f"UPDATE material_reconciliations SET movement_id=? WHERE {SCOPE} AND id=?",
                        (record["id"],p.tenant_id,p.farm_id,reconciliation_id))
            return record,event
        return write(p,key,endpoint,body,apply)

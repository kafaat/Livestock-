"""Authenticated projection of owner facts; local sales documents and collections."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import hmac
import json
import re
import sqlite3
import time
from typing import Annotated, Literal, get_args
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator
from starlette.responses import JSONResponse

from common.api import DomainError, bearer_token, install_errors, require_key
from common.auth import Principal
from common.db import Database, canonical_json, fingerprint, now_utc
from common.outbox import (INGEST, KEY_NAMES, OUTBOX_SCHEMA, ack_signature, append_event, load_key,
                           signature)

SCHEMA = """
CREATE TABLE IF NOT EXISTS economics_schema(version INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO economics_schema(version) VALUES(1);
CREATE TABLE IF NOT EXISTS economic_receipts (
 event_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, producer TEXT NOT NULL,
 source_sequence INTEGER NOT NULL, payload_hash TEXT NOT NULL, envelope_json TEXT NOT NULL,
 receipt TEXT NOT NULL, accepted_at TEXT NOT NULL, recorded_at TEXT NOT NULL, projected_json TEXT NOT NULL,
 UNIQUE(tenant_id,farm_id,producer,source_sequence)
);
CREATE TABLE IF NOT EXISTS financial_history (
 id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, kind TEXT NOT NULL,
 invoice_id TEXT, reverses_id TEXT UNIQUE, record_json TEXT NOT NULL, recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS financial_scope ON financial_history(tenant_id,farm_id,invoice_id);
CREATE TABLE IF NOT EXISTS financial_requests (
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, actor_id TEXT NOT NULL, endpoint TEXT NOT NULL,
 operation_id TEXT NOT NULL, request_hash TEXT NOT NULL, record_id TEXT NOT NULL REFERENCES financial_history(id),
 PRIMARY KEY(tenant_id,farm_id,actor_id,endpoint,operation_id)
);
""" + OUTBOX_SCHEMA
for table in ("economic_receipts","financial_history","financial_requests"):
    for operation in ("UPDATE","DELETE"):
        SCHEMA += f"""
CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation.lower()}
BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT, 'financial facts are immutable'); END;
"""

from services.economics.allocation_schema import SCHEMA as ALLOCATION_SCHEMA

SCHEMA += ALLOCATION_SCHEMA

Currency = Literal["SAR","YER","USD","EUR","AED","QAR"]
CURRENCIES = {"SAR","YER","USD","EUR","AED","QAR"}
Label = Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=250)]
Species = Literal["cattle","sheep","goat"]
Activity = Literal["dairy","meat","breeding","calf_rearing","fattening","maintenance","mixed"]
# Herd's milk-observation vocabulary (services/herd/contracts.py Milk.activity);
# a contract test keeps the two copies equal without importing across services.
MILK_ACTIVITIES = ("milk","mixed","meat","breeding","fattening","replacement","other")
MONEY_KEYS = ("acquisition_cost","feed_expense","material_acquisition","material_expense","sales","invoiced","cash_collected")


def money_minor(value):
    if not isinstance(value,str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,16})(?:\.[0-9]{1,2})?",value):
        raise ValueError("Use a nonnegative amount with at most two decimal places.")
    whole,_,fraction = value.partition(".")
    minor = int(whole)*100+int(fraction.ljust(2,"0"))
    if minor>=2**63:
        raise ValueError("Amount exceeds range.")
    return minor


def money(value):
    sign = "-" if value<0 else ""
    return f"{sign}{abs(value)//100}.{abs(value)%100:02d}"


def timestamp(value):
    if not isinstance(value,str) or len(value)>40 or "T" not in value:
        raise ValueError("Use an explicit offset timestamp.")
    parsed = datetime.fromisoformat(value.replace("Z","+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Use an explicit offset timestamp.")
    return parsed.astimezone(timezone.utc)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid",strict=True)


class Envelope(Input):
    event_id: Label
    schema_version: Literal[1]
    producer: Label
    event_type: Label
    resource_id: Label
    tenant_id: Label
    farm_id: Label
    actor_id: Label
    operation_id: Label
    aggregate_version: int = Field(ge=1,le=2**63-1)
    source_sequence: int = Field(ge=1,le=2**63-1)
    occurred_at: str
    recorded_at: str
    payload: dict

    @model_validator(mode="after")
    def check_fields(self):
        if str(UUID(self.event_id))!=self.event_id:
            raise ValueError("Invalid event identifier.")
        timestamp(self.occurred_at)
        timestamp(self.recorded_at)
        return self


class Financial(Input):
    kind: Literal["sale","invoice","collection","reference"]
    ledger_owner: Literal["local_operational","external_erp"]
    occurred_at: str
    reference: Label
    currency: Currency | None = None
    amount: str | None = None
    invoice_id: str | None = None
    species: Species | None = None
    activity: Activity | None = None

    @model_validator(mode="after")
    def valid_record(self):
        timestamp(self.occurred_at)
        if self.ledger_owner=="external_erp":
            if self.kind!="reference" or any(x is not None for x in (self.currency,self.amount,self.invoice_id)):
                raise ValueError("External ledger references carry no local accounting amount.")
        elif self.kind=="reference" or self.currency is None or self.amount is None or money_minor(self.amount)==0:
            raise ValueError("A local financial fact requires a positive amount and currency.")
        if (self.kind=="collection") != bool(self.invoice_id):
            raise ValueError("A collection must reference its original invoice.")
        if self.invoice_id and str(UUID(self.invoice_id))!=self.invoice_id:
            raise ValueError("Invalid invoice identifier.")
        return self


class Reversal(Input):
    reason: Label
    expected_version: Literal[1]


# Payload key holding the owner's record for each supply fact. The producer key
# authenticates a service, not a farm, so every record must repeat the envelope's
# resource and farm. Supply has written both fields on every record since v5.
SUPPLY_FACTS = {"feed_lot.received":"receipt","feed_issue.recorded":"issue","feed_issue.voided":"issue",
                "stock.movement_recorded":"record","material_lot.received":"record",
                "material.movement_recorded":"record","feeding.recorded":"record",
                "ration.version_recorded":"record","material.reconciliation_requested":"record",
                "material.reconciliation_corrected":"record"}
IDENTIFIER = re.compile(r"[^\x00-\x1f\x7f]{1,250}")


def identifier(value):
    if not isinstance(value,str) or not IDENTIFIER.fullmatch(value) or value!=value.strip():
        raise ValueError("Invalid identifier.")
    return value


def owned(fact,event,*,farm_required=True):
    """Bind a producer record to the signed envelope's resource and farm."""
    if not isinstance(fact,dict) or fact.get("id")!=event.resource_id:
        raise ValueError("Source fact does not name the envelope resource.")
    if fact.get("farm_id",None if farm_required else event.farm_id)!=event.farm_id:
        raise ValueError("Source fact belongs to another farm.")
    return fact


def project(event):
    """Derive only authorized measurement kinds from validated producer facts."""
    kind = event.event_type
    payload = event.payload
    if event.producer=="tracking-service":
        if not kind.startswith("tracking."):
            raise ValueError("Unexpected event type for tracking evidence.")
        owned(payload,event)
        return {}
    if event.producer!="supply-service":
        if kind.startswith(("feed_lot.","feed_issue.","stock.","feeding.","ration.","material.","material_lot.",
                            "tracking.")):
            raise ValueError("Unexpected producer for this evidence.")
        if event.producer!="livestock-core":
            raise ValueError("Unexpected producer.")
        # Core payloads name their resource and never another farm (clinical text stays in Core).
        if (payload.get("resource_id")!=event.resource_id
                or payload.get("farm_id",event.farm_id)!=event.farm_id):
            raise ValueError("Core fact does not belong to the envelope.")
        if kind=="milk.observed":
            if (payload["level"] not in {"individual","group","tank"}
                    or payload["unit"] not in {"kg","L"} or payload.get("species") not in {"cattle","goat","sheep",None}
                    or payload.get("activity") not in (*MILK_ACTIVITIES,None)
                    or payload["measurement_status"] not in {"unknown_calibration","calibration_referenced"}
                    or payload["disposition"] not in {"produced","excluded","calf_internal","delivered","sold"}
                    or not isinstance(payload["quantity"],str)
                    or not re.fullmatch(r"(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,6})?",payload["quantity"])):
                raise ValueError("Invalid milk observation.")
            return {"kind":"milk","resource_id":event.resource_id,"occurred_at":event.occurred_at,
                    "species":payload.get("species"),"activity":payload.get("activity"),
                    "level":payload["level"],"unit":payload["unit"],"disposition":payload["disposition"],
                    "measurement_status":payload["measurement_status"],"reported_quantity":payload["quantity"]}
        return {}
    if kind not in SUPPLY_FACTS:
        raise ValueError("Unsupported supply fact.")
    fact = owned(payload[SUPPLY_FACTS[kind]],event)
    if kind in {"ration.version_recorded","material.reconciliation_requested","material.reconciliation_corrected"}:
        return {}
    if kind=="feeding.recorded":
        if fact["species"] not in {"goat","sheep","cattle"} or fact["activity"] not in get_args(Activity):
            raise ValueError("Invalid feeding scope.")
        values = {k:fact[k] for k in ("consumed_kg","consumed_dm_kg")}
        for value in values.values():
            if value is not None and (not isinstance(value,str) or
                                      not re.fullmatch(r"(?:0|[1-9][0-9]{0,13})(?:\.[0-9]{1,16})?",value)):
                raise ValueError("Invalid mass.")
        wet, dry = values["consumed_kg"], values["consumed_dm_kg"]
        if dry is not None and (wet is None or Decimal(dry) > Decimal(wet)):
            raise ValueError("Dry matter cannot exceed known consumed mass.")
        return dict(values,species=fact["species"],activity=fact["activity"],kind="feeding")
    if fact["currency"] not in CURRENCIES:
        raise ValueError("Invalid source currency.")
    if kind=="material_lot.received":
        key,field,sign = "material_acquisition","total_cost",1
    elif kind=="material.movement_recorded":
        if fact["kind"]=="transfer":
            return {}
        if fact["kind"] not in {"waste","issue"}:
            raise ValueError("Unsupported material movement.")
        key,field,sign="material_expense","cost",1
    elif kind=="feed_lot.received":
        key,field,sign = "acquisition_cost","total_cost",1
    elif kind in {"feed_issue.recorded","feed_issue.voided"}:
        # Reports read the issued animal and time back from the stored receipt.
        identifier(fact["animal_id"])
        timestamp(fact["occurred_at"])
        key,field,sign = "feed_expense","cost",1
        if kind=="feed_issue.voided":
            field,sign = "restored_cost",-1
            if fact["currency"]!=payload["currency"]:
                raise ValueError("Restored currency mismatch.")
    else:
        key,field = "feed_expense","cost"
        sign = {"increase":-1,"decrease":1}[fact["stock_direction"]]
        # Supply and every report treat "" like an absent link; anything else must be an identifier.
        for link in ("issue_id","movement_id"):
            if fact.get(link) not in (None,""):
                identifier(fact[link])
    amount = payload[field] if field=="restored_cost" else fact[field]
    return {"kind":"cost","currency":fact["currency"],"field":key,"minor":sign*money_minor(amount)}


def authenticated_data(raw,headers):
    producer = headers.get("x-event-producer","")
    stamp = headers.get("x-event-timestamp","")
    sig = headers.get("x-event-signature","")
    try:
        if producer not in KEY_NAMES or not re.fullmatch(r"[0-9]{1,12}",stamp) or abs(time.time()-int(stamp))>300:
            raise ValueError
        key = load_key(producer)
        if not hmac.compare_digest(signature(key,stamp,raw),sig):
            raise ValueError
    except (ValueError,OSError,UnicodeError,TypeError):
        raise DomainError(401,"INVALID_EVENT_SIGNATURE","تعذر توثيق الرسالة من الخدمة المنتجة.")
    try:
        data = json.loads(raw)
        if canonical_json(data).encode()!=raw:
            raise ValueError
        event = Envelope.model_validate(data)
        if event.model_dump()!=data or type(data["schema_version"]) is not int:
            raise ValueError
    except (ValueError,TypeError,UnicodeError,OverflowError,RecursionError):
        raise DomainError(422,"INVALID_EVENT","صيغة الحدث غير صالحة.")
    if event.producer!=producer:
        raise DomainError(403,"PRODUCER_MISMATCH","المنتج لا يطابق هوية المفتاح.")
    return event,key


def create_app(db_path, access_client, *, clock=now_utc, stale_after_seconds=3600, core_client=None, supply_client=None):
    db = Database(db_path)
    db.initialize(SCHEMA)
    app = FastAPI(title="Livestock Economics",version="9.0.0")
    install_errors(app)
    app.state.db = db

    def now():
        value = clock()
        return timestamp(value) if isinstance(value,str) else value.astimezone(timezone.utc)

    async def authorize(request,farm_id,permission):
        p = await access_client.authorize(bearer_token(request),farm_id,permission)
        if p.farm_id!=farm_id:
            raise DomainError(503,"ACCESS_PROTOCOL_ERROR","تعذر مطابقة نطاق المزرعة.")
        return p

    @app.get("/health/live")
    async def live():
        return {"status":"ok","service":"economics"}

    @app.get("/health/ready")
    async def ready():
        try:
            db.require_schema(SCHEMA)
            with closing(db.connect()) as con:
                if [row["version"] for row in con.execute("SELECT version FROM economics_schema")]!=[1]:
                    raise ValueError("schema version")
        except (sqlite3.Error,ValueError) as exc:
            raise DomainError(503,"DATABASE_NOT_READY","قاعدة الاقتصاد غير جاهزة.") from exc
        return {"status":"ready","service":"economics","schema_version":1}

    @app.post(INGEST)
    async def ingest(request:Request):
        event,key = authenticated_data(await request.body(),request.headers)
        p = Principal(event.actor_id,event.tenant_id,event.farm_id,"producer")
        data = event.model_dump()
        digest = fingerprint(data)
        scope = (p.tenant_id,p.farm_id)
        with db.transaction(principal=p) as con:
            row = con.execute("SELECT receipt,payload_hash FROM economic_receipts "
                              "WHERE event_id=? AND tenant_id=? AND farm_id=?",(event.event_id,*scope)).fetchone()
            if row:
                if row["payload_hash"]!=digest:
                    raise DomainError(409,"EVENT_CONFLICT","محتوى الحدث المعاد مختلف.")
                receipt = row["receipt"]
            else:
                try:
                    projection = project(event)
                except (KeyError,ValueError,TypeError,OverflowError):
                    raise DomainError(422,"INVALID_FACT","بيانات الواقعة لا تطابق عقد المصدر.")
                receipt = str(uuid4())
                inserted = con.execute("INSERT INTO economic_receipts VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                                       "ON CONFLICT DO NOTHING",(event.event_id,*scope,event.producer,
                                       event.source_sequence,digest,canonical_json(data),receipt,now().isoformat(),
                                       event.recorded_at,canonical_json(projection)))
                if inserted.rowcount!=1:
                    raise DomainError(409,"EVENT_CONFLICT","يتعارض معرف الحدث أو ترتيبه مع واقعة محفوظة.")
        ack = {"event_id":event.event_id,"payload_hash":digest,"receipt":receipt,"replay":bool(row)}
        return JSONResponse(ack,headers={"X-Ack-Signature":ack_signature(key,ack)})

    def history(con,p):
        return [json.loads(row["record_json"]) for row in con.execute(
            "SELECT record_json FROM financial_history WHERE tenant_id=? AND farm_id=? ORDER BY recorded_at,id",
            (p.tenant_id,p.farm_id)).fetchall()]

    @app.get("/v1/farms/{farm_id}/financial-records")
    async def financial_records(farm_id:str,request:Request):
        p = await authorize(request,farm_id,"economics.read")
        with closing(db.connect(principal=p)) as con:
            return {"items":history(con,p)}

    def write(p,key,endpoint,body,action):
        digest = fingerprint(body.model_dump())
        scope = (p.tenant_id,p.farm_id)
        with db.transaction(principal=p) as con:
            old = con.execute("SELECT r.request_hash,h.record_json FROM financial_requests r JOIN financial_history h "
                              "ON h.id=r.record_id AND h.tenant_id=r.tenant_id AND h.farm_id=r.farm_id "
                              "WHERE r.tenant_id=? AND r.farm_id=? AND r.actor_id=? AND r.endpoint=? AND r.operation_id=?",
                              (*scope,p.actor_id,endpoint,key)).fetchone()
            if old:
                if old["request_hash"]!=digest:
                    raise DomainError(409,"IDEMPOTENCY_CONFLICT","المعرف مستخدم لمحتوى آخر.")
                return JSONResponse(json.loads(old["record_json"]))
            stamp = now().isoformat()
            record = action(con,stamp)
            record.update(id=str(uuid4()),farm_id=p.farm_id,version=1,recorded_at=stamp,recorded_by=p.actor_id)
            con.execute("INSERT INTO financial_history VALUES (?,?,?,?,?,?,?,?)",(record["id"],*scope,record["kind"],
                        record.get("invoice_id"),record.get("reverses_id"),canonical_json(record),stamp))
            con.execute("INSERT INTO financial_requests VALUES (?,?,?,?,?,?,?)",(*scope,p.actor_id,endpoint,key,digest,record["id"]))
            append_event(con,p,producer="economics-service",event_type="financial."+record["kind"],
                         resource_id=record["id"],aggregate_version=1,operation_id=key,payload=record,
                         occurred_at=record["occurred_at"],recorded_at=stamp)
        return JSONResponse(record,status_code=201)

    def original(con,p,identifier):
        row = con.execute("SELECT record_json FROM financial_history WHERE tenant_id=? AND farm_id=? AND id=?",
                          (p.tenant_id,p.farm_id,identifier)).fetchone()
        if row is None:
            raise DomainError(404,"RECORD_NOT_FOUND","السجل المالي غير موجود.")
        reversed_row = con.execute("SELECT id FROM financial_history WHERE tenant_id=? AND farm_id=? AND reverses_id=?",
                                   (p.tenant_id,p.farm_id,identifier)).fetchone()
        if reversed_row:
            raise DomainError(409,"RECORD_REVERSED","سبق عكس هذا السجل.")
        return json.loads(row["record_json"])

    def collected_minor(con,p,invoice_id):
        rows = con.execute("SELECT c.record_json FROM financial_history c WHERE c.tenant_id=? AND c.farm_id=? "
                           "AND c.kind='collection' AND c.invoice_id=? AND NOT EXISTS (SELECT 1 FROM financial_history r "
                           "WHERE r.reverses_id=c.id AND r.tenant_id=c.tenant_id AND r.farm_id=c.farm_id)",
                           (p.tenant_id,p.farm_id,invoice_id)).fetchall()
        return sum(money_minor(json.loads(row["record_json"])["amount"]) for row in rows)

    @app.post("/v1/farms/{farm_id}/financial-records")
    async def create_record(farm_id:str,body:Financial,request:Request):
        p = await authorize(request,farm_id,"economics.write")
        def apply(con,stamp):
            if timestamp(body.occurred_at)>timestamp(stamp):
                raise DomainError(422,"FUTURE_FINANCIAL_RECORD","لا يمكن تسجيل واقعة مالية مستقبلية.")
            result = body.model_dump()
            if body.invoice_id:
                invoice = original(con,p,body.invoice_id)
                if (invoice["kind"]!="invoice" or invoice["currency"]!=body.currency
                        or timestamp(body.occurred_at)<timestamp(invoice["occurred_at"])):
                    raise DomainError(422,"INVALID_INVOICE","الفاتورة أو العملة أو التاريخ غير متطابق.")
                for field in ("species","activity"):
                    if result[field] is not None and result[field]!=invoice[field]:
                        raise DomainError(422,"INVALID_INVOICE","تخصيص التحصيل يخالف الفاتورة.")
                    result[field] = invoice[field]
                if collected_minor(con,p,body.invoice_id)+money_minor(body.amount)>money_minor(invoice["amount"]):
                    raise DomainError(409,"COLLECTION_EXCEEDS_INVOICE","يتجاوز التحصيل المتبقي من الفاتورة.")
            return result
        return write(p,require_key(request),"financial.create",body,apply)

    @app.post("/v1/farms/{farm_id}/financial-records/{record_id}/reverse")
    async def reverse(farm_id:str,record_id:str,body:Reversal,request:Request):
        p = await authorize(request,farm_id,"economics.write")
        def apply(con,stamp):
            target = original(con,p,record_id)
            if target["kind"]=="reversal" or (target["kind"]=="invoice" and collected_minor(con,p,record_id)>0):
                raise DomainError(409,"INVALID_REVERSAL","لا يمكن عكس هذا السجل قبل تسوية تحصيلاته.")
            return dict(kind="reversal",reason=body.reason,reverses_id=record_id,ledger_owner=target["ledger_owner"],
                        reference=target["reference"],occurred_at=stamp)
        return write(p,require_key(request),"financial.reverse."+record_id,body,apply)

    @app.get("/v1/farms/{farm_id}/reports/summary")
    async def summary(farm_id:str,request:Request):
        p = await authorize(request,farm_id,"economics.read")
        with db.transaction(principal=p) as con:
            rows = con.execute("SELECT event_id,producer,source_sequence,recorded_at,accepted_at,projected_json "
                               "FROM economic_receipts WHERE tenant_id=? AND farm_id=? ORDER BY producer,source_sequence",
                               (p.tenant_id,p.farm_id)).fetchall()
            records = history(con,p)
        return dict(summarize(rows,records,now(),stale_after_seconds),farm_id=p.farm_id)

    @app.get("/v1/farms/{farm_id}/reports/period")
    async def period_report(farm_id:str,request:Request,from_at:str,until_at:str,revenue_basis:Literal["sale","invoice"]):
        p=await authorize(request,farm_id,"economics.read")
        try:
            start,end=timestamp(from_at),timestamp(until_at)
            if start>=end:
                raise ValueError
        except (ValueError,TypeError,OverflowError):
            raise DomainError(422,"INVALID_PERIOD","يلزم تحديد فترة موجبة بوقت ذي إزاحة زمنية.")
        with db.transaction(principal=p) as con:
            rows=con.execute("SELECT source_sequence,envelope_json,projected_json FROM economic_receipts "
                             "WHERE tenant_id=? AND farm_id=? AND producer='supply-service' ORDER BY source_sequence",
                             (p.tenant_id,p.farm_id)).fetchall()
            documents=history(con,p)
        expenses,unmatched = period_expenses(rows,start,end)
        revenues={}
        reversed_ids={doc["reverses_id"] for doc in documents if doc["kind"]=="reversal"}
        for doc in documents:
            if doc["kind"]==revenue_basis and start<=timestamp(doc["occurred_at"])<end:
                currency=doc["currency"]
                revenues.setdefault(currency,0)
                if doc["id"] not in reversed_ids:
                    revenues[currency]+=money_minor(doc["amount"])
        last=rows[-1]["source_sequence"] if rows else None
        contiguous=bool(rows) and len(rows)==last
        items=[]
        for currency in sorted(expenses.keys()|revenues.keys()):
            collected=revenues.get(currency)
            cost=expenses.get(currency)
            contribution=money(collected-cost) if contiguous and not unmatched and collected is not None and cost is not None else None
            items.append({"currency":currency,"recorded_revenue":money(collected) if collected is not None else None,
                          "confirmed_direct_expense":money(cost) if cost is not None else None,"documented_contribution":contribution})
        return {"farm_id":p.farm_id,"from_at":from_at,"until_at":until_at,"as_of":now().isoformat(),"revenue_basis":revenue_basis,
                "by_currency":items,"last_confirmed_supply_sequence":last,"source_gaps":None if last is None else last-len(rows),
                "unmatched_cost_corrections":unmatched,"net_profit":None,"completeness":"full_period_costs_and_revenues_unverified",
                "corrections":"restated_to_latest_confirmed_records"}

    from services.economics.allocations import install as install_allocations
    install_allocations(app,db,authorize,now)
    from services.economics.production import install as install_production
    install_production(app,db,authorize,now,core_client,supply_client)
    from services.economics.milk_cost import install as install_milk_cost
    install_milk_cost(app,db,authorize,now,core_client,supply_client)
    from services.economics.operational_report import install as install_operational_report
    install_operational_report(app,db,authorize,now,core_client,supply_client)
    from services.economics.farm_cycle import install as install_farm_cycle
    install_farm_cycle(app,db,authorize,now,core_client,supply_client)
    return app


def period_expenses(rows,start,end):
    """Restate only the original expense period for each confirmed offset."""
    expenses = {}
    original_dates = {}
    unmatched = 0
    # Receipts are ordered by the producer's transaction sequence, even if they
    # reached Economics in a different order. Only confirmed origins qualify.
    for row in rows:
        fact = json.loads(row["projected_json"])
        if fact.get("kind") != "cost":
            continue
        event = json.loads(row["envelope_json"])
        kind = event["event_type"]
        currency = fact["currency"]
        date = timestamp(event["occurred_at"])
        origin = None
        if kind == "feed_issue.voided":
            origin = ("feed_issue.recorded",event["resource_id"])
        elif kind == "stock.movement_recorded":
            record = event["payload"]["record"]
            if record["stock_direction"] == "increase":
                origin = (("feed_issue.recorded",record["issue_id"]) if record.get("issue_id")
                          else ("stock.movement_recorded",record.get("movement_id")))
        if origin is not None:
            date = original_dates.get((*origin,currency))
            if date is None:
                unmatched += 1
                continue
        elif kind in {"feed_issue.recorded","stock.movement_recorded"}:
            original_dates[(kind,event["resource_id"],currency)] = date
        if start <= date < end:
            expenses.setdefault(currency,0)
            if fact["field"] in {"feed_expense","material_expense"}:
                expenses[currency] += fact["minor"]
    return expenses,unmatched


def summarize(rows,records,as_of,stale_after):
    from decimal import Decimal
    costs = {}
    groups = {}
    milk = []
    coverage = {name:{"status":"unknown","confirmed_count":0,"last_confirmed_event":None,
                      "last_sequence":None,"missing_sequences":None,"age_seconds":None}
                for name in KEY_NAMES}
    for row in rows:
        source = coverage[row["producer"]]
        source["confirmed_count"] += 1
        source.update(last_sequence=row["source_sequence"],last_confirmed_event=row["event_id"],
                      recorded_at=row["recorded_at"],accepted_at=row["accepted_at"])
        fact = json.loads(row["projected_json"])
        if fact.get("kind")=="cost":
            totals = costs.setdefault(fact["currency"],dict.fromkeys(MONEY_KEYS,0))
            totals[fact["field"]] += fact["minor"]
        if fact.get("kind")=="milk":
            milk.append({k:v for k,v in fact.items() if k!="kind"})
        if fact.get("kind")=="feeding":
            group = groups.setdefault((fact["species"],fact["activity"]),{"feeding_events":0,
                                      "consumed_kg":Decimal(0),"consumed_dm_kg":Decimal(0)})
            group["feeding_events"] += 1
            for key in ("consumed_kg","consumed_dm_kg"):
                group[key] = (group[key]+Decimal(fact[key]) if group[key] is not None and fact[key] is not None else None)
    for source in coverage.values():
        if source["confirmed_count"]:
            age = max(0,int((as_of-timestamp(source["recorded_at"])).total_seconds()))
            holes = source["last_sequence"]-source["confirmed_count"]
            source.update(age_seconds=age,missing_sequences=holes,
                          status="partial" if holes else "stale" if age>stale_after else "confirmed_through_event")
    reversed_ids = {r["reverses_id"] for r in records if r["kind"]=="reversal"}
    categories = {"sale":"sales","invoice":"invoiced","collection":"cash_collected"}
    for record in records:
        if record["kind"] not in categories:
            continue
        totals = costs.setdefault(record["currency"],dict.fromkeys(MONEY_KEYS,0))
        if record["id"] not in reversed_ids:
            totals[categories[record["kind"]]] += money_minor(record["amount"])
    by_currency = []
    for currency,total in sorted(costs.items()):
        result = {k:money(v) for k,v in total.items()}
        if coverage["supply-service"]["status"]=="unknown":
            result.update(acquisition_cost=None,feed_expense=None,material_acquisition=None,material_expense=None)
        by_currency.append(dict(currency=currency,**result))
    return {"as_of":as_of.isoformat(),"milk_observations":milk,"coverage":coverage,"by_currency":by_currency,
            "operating_margin":{"value":None,"status":"undetermined","reason":"complete_period_costs_and_revenues_unverified"},
            "consistency":"confirmed_events_only","ledger_owner":"local_operational",
            "external_erp_references":sum(r["kind"]=="reference" and r["id"] not in reversed_ids for r in records),
            "by_species_activity":[dict(species=s,activity=a,feeding_events=g["feeding_events"],
                                       consumed_kg=str(g["consumed_kg"]) if g["consumed_kg"] is not None else None,
                                       consumed_dm_kg=str(g["consumed_dm_kg"]) if g["consumed_dm_kg"] is not None else None)
                                   for (s,a),g in sorted(groups.items())]}

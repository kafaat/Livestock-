"""Transactional producer outboxes and bounded, authenticated HTTP delivery."""
import asyncio
import hashlib
import hmac
import json
import os
import stat
import time
import sqlite3
from urllib.parse import urlsplit
from contextlib import asynccontextmanager, closing, suppress
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import httpx
from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from common.api import DomainError, bearer_token
from common.auth import Principal
from common.db import canonical_json, fingerprint, now_utc


OUTBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS domain_outbox (
 event_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL,
 producer TEXT NOT NULL, source_sequence INTEGER NOT NULL,
 envelope_json TEXT NOT NULL, payload_hash TEXT NOT NULL,
 UNIQUE(tenant_id,farm_id,producer,source_sequence)
);
CREATE TABLE IF NOT EXISTS domain_delivery (
 event_id TEXT PRIMARY KEY REFERENCES domain_outbox(event_id),
 tenant_id TEXT NOT NULL, farm_id TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 acknowledged_at TEXT, last_failure TEXT, receipt TEXT
);
CREATE TRIGGER IF NOT EXISTS immutable_domain_outbox_update
BEFORE UPDATE ON domain_outbox BEGIN SELECT RAISE(ABORT, 'outbox facts are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_domain_outbox_delete
BEFORE DELETE ON domain_outbox BEGIN SELECT RAISE(ABORT, 'outbox facts are immutable'); END;
"""
KEY_NAMES = {"supply-service": "LIVESTOCK_SUPPLY_EVENT_KEY_FILE",
             "livestock-core": "LIVESTOCK_CORE_EVENT_KEY_FILE",
             "tracking-service": "LIVESTOCK_TRACKING_EVENT_KEY_FILE"}
INGEST = "/internal/v1/events"
SCOPE = "o.tenant_id=? AND o.farm_id=? AND o.producer=?"
SELECT = ("SELECT o.*, d.attempts,d.acknowledged_at,d.last_failure,d.receipt "
          "FROM domain_outbox o JOIN domain_delivery d ON d.event_id=o.event_id "
          "AND d.tenant_id=o.tenant_id AND d.farm_id=o.farm_id WHERE " + SCOPE)


def append_event(con, principal, *, producer, event_type, resource_id, aggregate_version,
                 operation_id, payload, occurred_at, recorded_at):
    scope = (principal.tenant_id, principal.farm_id, producer)
    identity = [*scope, principal.actor_id, event_type, resource_id, aggregate_version, operation_id]
    event_id = str(uuid5(NAMESPACE_URL, canonical_json(identity)))
    sequence = con.execute(
        "SELECT COALESCE(MAX(source_sequence),0)+1 AS n FROM domain_outbox "
        "WHERE tenant_id=? AND farm_id=? AND producer=?", scope).fetchone()["n"]
    event = dict(event_id=event_id, schema_version=1, producer=producer, source_sequence=sequence,
                 event_type=event_type, tenant_id=principal.tenant_id, farm_id=principal.farm_id,
                 actor_id=principal.actor_id, resource_id=resource_id, aggregate_version=aggregate_version,
                 operation_id=operation_id, occurred_at=occurred_at, recorded_at=recorded_at, payload=payload)
    encoded = canonical_json(event)
    if len(encoded.encode("utf-8"))>65536:
        raise DomainError(413,"EVENT_TOO_LARGE","حجم الواقعة يتجاوز عقد التسليم.")
    con.execute("INSERT INTO domain_outbox "
                "(event_id,tenant_id,farm_id,producer,source_sequence,envelope_json,payload_hash) "
                "VALUES (?,?,?,?,?,?,?)", (event_id,*scope,sequence,encoded,fingerprint(event)))
    con.execute("INSERT INTO domain_delivery (event_id,tenant_id,farm_id) VALUES (?,?,?)",
                (event_id,principal.tenant_id,principal.farm_id))
    return event


def load_key(producer):
    path = os.environ.get(KEY_NAMES[producer])
    if not path:
        raise ValueError("unconfigured")
    with Path(path).open("rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError("private file required")
        key = stream.read(4097).rstrip(b"\r\n")
    if not 32 <= len(key) <= 4096:
        raise ValueError("invalid key size")
    return key


def signature(key, timestamp, body):
    return hmac.new(key, b"POST\n/internal/v1/events\n" + timestamp.encode("ascii") + b"\n" + body,
                    hashlib.sha256).hexdigest()


def ack_signature(key, ack):
    return hmac.new(key,b"ACK\n"+canonical_json(ack).encode(),hashlib.sha256).hexdigest()


class Dispatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    event_id: str = Field(min_length=36, max_length=36)


def view(row):
    return {"envelope": json.loads(row["envelope_json"]), "payload_hash": row["payload_hash"],
            "attempts": row["attempts"], "acknowledged_at": row["acknowledged_at"],
            "last_failure": row["last_failure"], "receipt":row["receipt"]}


async def deliver(row, producer):
    configured = os.environ.get("LIVESTOCK_ECONOMICS_URL", "")
    parsed = urlsplit(configured)
    if (parsed.scheme not in {"http","https"} or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path not in {"","/"} or parsed.query or parsed.fragment
            or "?" in configured or "#" in configured or chr(92) in configured
            or any(ord(char)<33 or ord(char)==127 for char in configured)
            or (parsed.port is not None and not 1<=parsed.port<=65535)):
        raise ValueError("invalid delivery origin")
    url = configured.rstrip("/")
    key = load_key(producer)
    timestamp = str(int(time.time()))
    raw = row["envelope_json"].encode()
    headers = {"Content-Type":"application/json","X-Event-Producer":producer,
               "X-Event-Timestamp":timestamp,"X-Event-Signature":signature(key,timestamp,raw)}
    async with httpx.AsyncClient(timeout=3,trust_env=False,follow_redirects=False) as client:
        async with client.stream("POST",url+INGEST,headers=headers,content=raw) as response:
            if response.status_code != 200:
                raise ValueError("delivery failed")
            content = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=4096):
                content.extend(chunk)
                if len(content)>4096:
                    raise ValueError("oversized acknowledgement")
            ack = json.loads(content)
            if (not isinstance(ack,dict) or set(ack)!={"event_id","payload_hash","receipt","replay"}
                    or ack["event_id"]!=row["event_id"] or ack["payload_hash"]!=row["payload_hash"]
                    or not isinstance(ack["receipt"],str) or not 1<=len(ack["receipt"])<=128
                    or type(ack["replay"]) is not bool
                    or not hmac.compare_digest(ack_signature(key,ack),response.headers.get("X-Ack-Signature",""))):
                raise ValueError("invalid acknowledgement")
            return ack["receipt"]


def update_delivery(db, p, producer, event_id, outcome, receipt=None):
    """Keep the network outside both scoped, serialized producer transactions."""
    args = (p.tenant_id,p.farm_id,producer,event_id)
    where = " WHERE tenant_id=? AND farm_id=? AND event_id=?"
    delivery_scope = (p.tenant_id,p.farm_id,event_id)
    with db.transaction(principal=p) as con:
        row = con.execute(SELECT+" AND o.event_id=?",args).fetchone()
        if row is None:
            raise DomainError(404,"EVENT_NOT_FOUND","الحدث غير موجود.")
        if row["acknowledged_at"]:
            return dict(row)
        if outcome=="start":
            con.execute("UPDATE domain_delivery SET attempts=attempts+1"+where,delivery_scope)
            return dict(row)
        if outcome=="failure":
            con.execute("UPDATE domain_delivery SET last_failure='delivery_unconfirmed'"+where,delivery_scope)
        else:
            con.execute("UPDATE domain_delivery SET last_failure=NULL,acknowledged_at=?,receipt=?"+where,
                        (now_utc(),receipt,*delivery_scope))
        return dict(con.execute(SELECT+" AND o.event_id=?",args).fetchone())


async def dispatch_stored(db,p,producer,event_id):
    row = await asyncio.to_thread(update_delivery,db,p,producer,event_id,"start")
    if row["acknowledged_at"]:
        return view(row)
    try:
        async with asyncio.timeout(6):
            receipt = await deliver(row,producer)
    except (ValueError,OSError,TimeoutError,httpx.HTTPError,httpx.InvalidURL,UnicodeError,TypeError,RecursionError):
        await asyncio.to_thread(update_delivery,db,p,producer,event_id,"failure")
        raise DomainError(503,"DELIVERY_UNCONFIRMED","تعذر تأكيد حفظ الحدث لدى المستلم.")
    return view(await asyncio.to_thread(update_delivery,db,p,producer,event_id,"ack",receipt))


def read_scopes(path):
    """Reload the explicitly authorized service delivery scopes without discovering other farms."""
    fd=os.open(path,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError("private regular scope file required")
        data=stream.read(65537)
        if len(data)>65536:
            raise ValueError("scope file too large")
    scopes=json.loads(data)
    if not isinstance(scopes,list) or len(scopes)>512:
        raise ValueError("scope list required")
    result=[]
    for scope in scopes:
        if not isinstance(scope,dict) or set(scope)!={"tenant_id","farm_id"}:
            raise ValueError("invalid scope")
        pair=(scope["tenant_id"],scope["farm_id"])
        if any(not isinstance(value,str) or not 1<=len(value)<=128 or not value.strip() for value in pair):
            raise ValueError("invalid scope identity")
        result.append(pair)
    return list(dict.fromkeys(result))


def pending_ids(db,p,producer,limit):
    with closing(db.connect(principal=p)) as con:
        return [r["event_id"] for r in con.execute(
            "SELECT o.event_id FROM domain_outbox o JOIN domain_delivery d ON d.event_id=o.event_id "
            "AND d.tenant_id=o.tenant_id AND d.farm_id=o.farm_id WHERE "+SCOPE+" AND d.acknowledged_at IS NULL "
            "ORDER BY d.attempts,o.source_sequence LIMIT ?",(p.tenant_id,p.farm_id,producer,limit))]


async def relay(db,producer,scope_file,state):
    offset=0
    backoff={}
    while True:
        try:
            scopes=await asyncio.to_thread(read_scopes,scope_file)
            state.update(status="running",scopes=set(scopes))
            backoff={scope:entry for scope,entry in backoff.items() if scope in state["scopes"]}
            attempted=0
            for _ in range(min(16,len(scopes))):
                scope=scopes[offset%len(scopes)]
                offset+=1
                delay,resume_at=backoff.get(scope,(0,0))
                if time.monotonic()<resume_at:
                    continue
                p=Principal(producer,scope[0],scope[1],"event_publisher")
                try:
                    for event_id in await asyncio.to_thread(pending_ids,db,p,producer,min(4,16-attempted)):
                        attempted+=1
                        await dispatch_stored(db,p,producer,event_id)
                    backoff.pop(scope,None)
                except (DomainError,sqlite3.Error,OSError):
                    delay=min(60,max(1,delay*2))
                    backoff[scope]=(delay,time.monotonic()+delay)
                if attempted>=16:
                    break
        except (ValueError,OSError,RecursionError,sqlite3.Error):
            state.update(status="configuration_unavailable",scopes=set())
        await asyncio.sleep(1)


def install_relay(app,db,producer):
    state={"status":"disabled","scopes":set()}
    existing=app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with existing(application) as context:
            configured=os.environ.get("LIVESTOCK_OUTBOX_SCOPES_FILE")
            task=None
            if configured:
                state["status"]="starting"
                task=asyncio.create_task(relay(db,producer,configured,state),name=producer+"-outbox")
            try:
                yield context
            finally:
                if task:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                state.update(status="disabled",scopes=set())
    app.router.lifespan_context=lifespan
    return state


def install_outbox_routes(app, db, access_client, *, producer, permission, public_view=None):
    relay_state=install_relay(app,db,producer)

    async def authorize(request,farm_id,perm):
        p = await access_client.authorize(bearer_token(request),farm_id,perm)
        if p.farm_id != farm_id:
            raise DomainError(503,"ACCESS_PROTOCOL_ERROR","تعذر مطابقة نطاق المزرعة.")
        return p

    @app.get("/v1/farms/{farm_id}/outbox")
    async def list_events(farm_id:str, request:Request, after:int=0, limit:int=100):
        p = await authorize(request,farm_id,permission.rsplit(".",1)[0]+".read")
        if after < 0 or not 1<=limit<=500:
            raise DomainError(422,"INVALID_PAGE","حد الصفحة غير صالح.")
        with closing(db.connect(principal=p)) as con:
            rows = con.execute(SELECT+" AND o.source_sequence>? ORDER BY o.source_sequence LIMIT ?",
                               (p.tenant_id,farm_id,producer,after,limit)).fetchall()
        items = [view(row) for row in rows]
        return {"items":[public_view(item) for item in items] if public_view else items,"relay":{"status":relay_state["status"],
                "scope_configured":(p.tenant_id,p.farm_id) in relay_state["scopes"]}}

    @app.post("/v1/farms/{farm_id}/outbox/dispatch")
    async def dispatch(farm_id:str, body:Dispatch, request:Request):
        p = await authorize(request,farm_id,permission.rsplit(".",1)[0]+".write")
        item = await dispatch_stored(db,p,producer,body.event_id)
        return public_view(item) if public_view else item

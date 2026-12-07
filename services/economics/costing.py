"""Expense origins, corrections and stored allocations; never a new ledger."""
import json

from services.economics.app import timestamp

SCOPE="tenant_id=? AND farm_id=?"


def expense_sources(events):
    sources={}
    origins={}
    unmatched=[]
    for item in events:
        event,fact=item["event"],item["fact"]
        if fact.get("kind")!="cost" or fact.get("field") not in {"feed_expense","material_expense"}:
            continue
        kind=event["event_type"]
        origin=None
        if kind=="feed_issue.voided":
            origin=("feed_issue.recorded",event["resource_id"],fact["currency"])
        elif kind=="stock.movement_recorded" and event["payload"]["record"]["stock_direction"]=="increase":
            record=event["payload"]["record"]
            origin=(("feed_issue.recorded",record["issue_id"],fact["currency"]) if record.get("issue_id")
                    else ("stock.movement_recorded",record.get("movement_id"),fact["currency"]))
        if origin is not None:
            original=origins.get(origin)
            if original is None:
                unmatched.append(item["event_id"])
            else:
                original["net_minor"]+=fact["minor"]
                original["correction_event_ids"].append(item["event_id"])
            continue
        source=dict(item,net_minor=fact["minor"],correction_event_ids=[])
        sources[item["event_id"]]=source
        origins[(kind,event["resource_id"],fact["currency"])]=source
    return sources,unmatched


def allocations(db,p):
    scope=(p.tenant_id,p.farm_id)
    with db.transaction(principal=p) as con:
        rows=con.execute(f"SELECT record_json FROM cost_allocations WHERE {SCOPE} ORDER BY id",scope).fetchall()
        result=[]
        for row in rows:
            allocation=json.loads(row["record_json"])
            policy=con.execute(f"SELECT record_json FROM allocation_policies WHERE {SCOPE} AND id=? AND version=?",
                               (*scope,allocation["policy_id"],allocation["policy_version"])).fetchone()
            result.append((allocation,json.loads(policy["record_json"]) if policy else None))
    return result


def exact_period(record,start,end):
    return timestamp(record["period_start"])==start and timestamp(record["period_end"])==end

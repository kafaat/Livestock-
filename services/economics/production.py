"""Read-only production calculations bound to authenticated owner evidence."""
from decimal import Decimal, InvalidOperation, localcontext
import json
from uuid import UUID

from fastapi import Request

from common.api import DomainError, bearer_token
from services.economics.app import Activity, money, money_minor, timestamp
from services.economics.evidence import protocol_error

SCOPE="tenant_id=? AND farm_id=?"


def decimal_text(value):
    text=format(value,"f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def ratio(numerator,denominator):
    with localcontext() as context:
        context.prec=180
        return decimal_text((numerator/denominator).quantize(Decimal("0.000000001")))


def add_decimal(total,value):
    with localcontext() as context:
        context.prec=180
        return total+Decimal(value)


def feeding_provenance(feeds):
    result=[]
    for feed in feeds:
        analysis=(feed.get("ration_evidence") or {}).get("analysis") or {}
        result.append({"feeding_id":feed["id"],"source":feed.get("source"),"source_unit":feed["unit"],
                       "interval_start":feed.get("interval_start"),"interval_end":feed.get("interval_end"),
                       "measurement_basis":feed.get("measurement_basis","unknown"),"coverage":feed.get("coverage","unknown"),
                       "ration_id":feed["ration_id"],"ration_version":feed["ration_version"],
                       "analysis_source":analysis.get("source"),"dry_matter_percent":analysis.get("dry_matter_percent")})
    return result


def projection(db,p,source):
    with db.transaction(principal=p) as con:
        rows=con.execute(f"SELECT * FROM economic_receipts WHERE {SCOPE} AND producer='supply-service' ORDER BY source_sequence",
                         (p.tenant_id,p.farm_id)).fetchall()
    last=rows[-1] if rows else None
    sequence=last["source_sequence"] if last else 0
    synchronized=(sequence==source["last_sequence"] and len(rows)==sequence
                  and (last is None or (last["event_id"]==source["last_event_id"] and last["payload_hash"]==source["last_payload_hash"])))
    coverage={"last_confirmed_supply_sequence":sequence,"source_supply_sequence":source["last_sequence"],
              "missing_event_sequences":sequence-len(rows),"synchronized":synchronized,
              "source_read_at":source["as_of"]}
    events=[dict(event=json.loads(row["envelope_json"]),fact=json.loads(row["projected_json"]),
                 event_id=row["event_id"],payload_hash=row["payload_hash"]) for row in rows]
    return events,coverage


def interval_coverage(feeds,start,end):
    intervals=[]
    missing=[]
    overlap=False
    for feed in feeds:
        left,right=feed.get("interval_start"),feed.get("interval_end")
        if left and right and feed.get("coverage")=="complete_interval":
            a,b=timestamp(left),timestamp(right)
            if a<start or b>end:
                continue
            intervals.append((a,b))
    cursor=start
    for left,right in sorted(intervals):
        if left<cursor:
            overlap=True
        if left>cursor:
            missing.append({"from_at":cursor.isoformat(),"until_at":left.isoformat()})
        cursor=max(cursor,right)
    if cursor<end:
        missing.append({"from_at":cursor.isoformat(),"until_at":end.isoformat()})
    return missing,overlap


def growth_report(p,as_of,animal,growth,source,events,coverage,activity):
    start,end=timestamp(growth["start"]),timestamp(growth["end"])
    feeds=[feed for feed in source["feedings"] if feed.get("animal_id")==animal["id"] and feed.get("activity")==activity]
    reasons=[]
    if growth["status"]!="computed":
        reasons.append(growth.get("reason") or "growth_not_measured")
    gain=Decimal(growth["gain_kg"]) if growth.get("gain_kg") is not None else None
    if gain is not None and gain<=0:
        reasons.append("nonpositive_growth")
    if not coverage["synchronized"]:
        reasons.append("supply_projection_incomplete")
    missing,overlap=interval_coverage(feeds,start,end)
    coverage.update(missing_intervals=missing,overlapping_intervals=overlap)
    if missing:
        reasons.append("feeding_interval_gaps")
    if overlap:
        reasons.append("overlapping_feeding_intervals")
    consumed=dm=Decimal(0)
    linked=[]
    for feed in feeds:
        if not feed.get("interval_start") or not feed.get("interval_end"):
            reasons.append("feeding_interval_missing")
        elif not start<=timestamp(feed["interval_start"])<timestamp(feed["interval_end"])<=end:
            reasons.append("feeding_interval_outside_weight_period")
        if feed.get("coverage")!="complete_interval":
            reasons.append("feeding_coverage_incomplete")
        if (feed.get("species")!=animal["species"] or feed.get("measurement_basis")!="measured_mass_balance"
                or not feed.get("source") or feed.get("consumed_kg") is None):
            reasons.append("consumption_not_measured")
        else:
            consumed=add_decimal(consumed,feed["consumed_kg"])
        if feed.get("consumed_dm_kg") is None or not (feed.get("ration_evidence") or {}).get("analysis"):
            reasons.append("dry_matter_analysis_missing")
        else:
            dm=add_decimal(dm,feed["consumed_dm_kg"])
        linked.extend(feed.get("feed_issue_ids") or [])
        if not feed.get("feed_issue_ids"):
            reasons.append("feeding_cost_link_missing")
    if not feeds:
        reasons.append("feeding_evidence_missing")
    if len(set(linked))!=len(linked):
        reasons.append("duplicate_issue_link")
    by_issue={item["event"]["resource_id"]:item for item in events if item["event"]["event_type"]=="feed_issue.recorded"}
    current={item["id"]:item for item in source["feed_issues"]}
    costs={}
    cost_events=[]
    for identifier in sorted(set(linked)):
        item,issue=by_issue.get(identifier),current.get(identifier)
        if not item or not issue:
            reasons.append("confirmed_issue_missing")
            continue
        original=item["event"]["payload"]["issue"]
        if issue["state"]!="active" or Decimal(issue["returned_quantity_kg"])!=0 or issue.get("correction_ids"):
            reasons.append("linked_issue_corrected")
            continue
        if (original["animal_id"]!=animal["id"] or not start<=timestamp(original["occurred_at"])<end
                or original["currency"]!=issue["currency"] or original["cost"]!=issue["cost"]):
            reasons.append("issue_evidence_mismatch")
            continue
        currency=issue["currency"]
        costs[currency]=costs.get(currency,0)+item["fact"]["minor"]
        cost_events.append(item["event_id"])
    if any(issue["state"]=="active" and issue["id"] not in linked for issue in current.values()):
        reasons.append("unlinked_period_feed_issues")
    if not costs:
        reasons.append("confirmed_cost_missing")
    reasons=sorted(set(reasons))
    determined=not reasons
    quantity_qualified=bool(feeds) and not {"consumption_not_measured","feeding_interval_missing","feeding_interval_outside_weight_period",
                                          "feeding_coverage_incomplete","feeding_interval_gaps","overlapping_feeding_intervals","linked_issue_corrected"}.intersection(reasons)
    return {"farm_id":p.farm_id,"as_of":as_of.isoformat(),"animal_id":animal["id"],"species":animal["species"],"activity":activity,
            "from_at":growth["start"],"until_at":growth["end"],"status":"computed" if determined else "undetermined","reasons":reasons,
            "growth":growth,"denominator":{"measurement_level":"individual","animal_count":1,"gain_kg":growth.get("gain_kg")},
            "feeding":{"consumed_kg":decimal_text(consumed) if quantity_qualified else None,
                       "consumed_dm_kg":decimal_text(dm) if quantity_qualified and "dry_matter_analysis_missing" not in reasons else None,
                       "consumption_basis":"measured_mass_balance" if "consumption_not_measured" not in reasons and feeds else "undetermined",
                       "feed_conversion_dm_kg_per_kg_gain":ratio(dm,gain) if determined else None},
            "by_currency":[{"currency":currency,"documented_feed_expense":money(value),
                            "cost_per_kg_gain":ratio(Decimal(value)/100,gain) if determined else None} for currency,value in sorted(costs.items())],
            "coverage":coverage,"provenance":{"feeding_ids":[feed["id"] for feed in feeds],"issue_ids":sorted(set(linked)),
                                                "feeding_evidence":feeding_provenance(feeds),
                                                "source_event_ids":cost_events,"weight_ids":[growth["first_weight_id"],growth["last_weight_id"]],
                                                "issue_correction_ids":sorted({rid for identifier in linked for rid in current.get(identifier,{}).get("correction_ids",[])})},
            "cost_scope":"documented_linked_feed_expense_only","precision_decimal_places":9,"net_profit":None}


def install(app,db,authorize,now,core,supply):
    @app.get("/v1/farms/{farm_id}/reports/growth-cost")
    async def growth_cost(farm_id:str,request:Request,animal_id:UUID,first_weight_id:UUID,last_weight_id:UUID,activity:Activity):
        p=await authorize(request,farm_id,"economics.read")
        if core is None or supply is None:
            raise DomainError(503,"EVIDENCE_UNAVAILABLE","خدمات مصادر الدليل غير مهيأة.")
        token=bearer_token(request)
        animal=await core.get_animal(token,farm_id,str(animal_id))
        growth=await core.get_growth(token,farm_id,str(animal_id),str(first_weight_id),str(last_weight_id))
        try:
            if timestamp(growth["start"])>=timestamp(growth["end"]):
                raise DomainError(422,"INVALID_WEIGHT_INTERVAL","رتب وزنين يفصل بينهما زمن موجب.")
            source=await supply.get_production_evidence(token,farm_id,growth["start"],growth["end"],animal_id=str(animal_id))
            events,coverage=projection(db,p,source)
            result=growth_report(p,now(),animal,growth,source,events,coverage,activity)
        except (KeyError,ValueError,TypeError,InvalidOperation) as error:
            raise protocol_error() from error
        current=await authorize(request,farm_id,"economics.read")
        if current!=p:
            raise DomainError(403,"AUTHORITY_CHANGED","تغير نطاق الجلسة أثناء قراءة الدليل.")
        return result

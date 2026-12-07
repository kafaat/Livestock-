"""Session-bound cost of recorded milk dispositions, with exact minor units."""
from decimal import Decimal, InvalidOperation
from uuid import UUID

from fastapi import Request

from common.api import DomainError, bearer_token
from services.economics.app import money, money_minor, timestamp
from services.economics.allocations import distribute
from services.economics.costing import allocations, exact_period, expense_sources
from services.economics.evidence import protocol_error
from services.economics.production import decimal_text, projection, ratio


def calculate(p,as_of,view,events,coverage,stored_allocations):
    session=view["session"]
    produced=Decimal(view["produced_quantity"])
    remaining=Decimal(view["unaccounted_quantity"])
    quantities={item["id"]:Decimal(item["effective_quantity"]) for item in view["dispositions"]}
    if (len(quantities)!=len(view["dispositions"]) or produced<0 or remaining<0 or any(q<0 for q in quantities.values())
            or sum(quantities.values(),Decimal(0))+remaining!=produced
            or view["complete"]!=(remaining==0)):
        raise protocol_error()
    sources,unmatched=expense_sources(events)
    start,end=timestamp(session["interval_start"]),timestamp(session["interval_end"])
    reasons=[]
    costs={}
    used_allocations=[]
    used_sources=[]
    used_policies=[]
    corrections=[]
    if not coverage["synchronized"]:
        reasons.append("supply_projection_incomplete")
    if unmatched:
        reasons.append("unmatched_cost_corrections")
    for allocation,policy in stored_allocations:
        if not policy:
            continue
        center=next((c for c in policy["centers"] if c["center_id"]==session["id"]),None)
        if center is None:
            continue
        if (not exact_period(policy,start,end) or center.get("species")!=session["species"]
                or center.get("activity")!=session["activity"]):
            reasons.append("allocation_dimensions_mismatch")
            continue
        used_allocations.append(allocation["id"])
        used_policies.append({"policy_id":policy["id"],"policy_version":policy["version"],"basis":policy["basis"],"source":policy["source"]})
        for allocated in allocation["sources"]:
            source=sources.get(allocated["event_id"])
            if source is None or source["payload_hash"]!=allocated["payload_hash"]:
                reasons.append("allocation_source_missing")
                continue
            used_sources.append(allocated["event_id"])
            corrections.extend(source["correction_event_ids"])
            if source["correction_event_ids"]:
                reasons.append("allocated_source_corrected")
            event=source["event"]
            if (session["level"]=="individual" and event["event_type"]=="feed_issue.recorded"
                    and event["payload"]["issue"]["animal_id"]!=session["subject_id"]):
                reasons.append("allocation_target_mismatch")
                continue
            currency=allocated["currency"]
            costs[currency]=costs.get(currency,0)+money_minor(allocated["by_center"][session["id"]])
    if not costs:
        reasons.append("session_cost_allocation_missing")
    if produced<=0:
        reasons.append("nonpositive_production_quantity")
    by_kind={kind:sum((quantities[item["id"]] for item in view["dispositions"] if item["disposition"]==kind),Decimal(0))
             for kind in ("excluded","calf_internal","delivered","sold")}
    if not view["dispositions"]:
        reasons.append("disposition_evidence_missing")
    reasons=sorted(set(reasons))
    items=[]
    parts={identifier:int(quantity*1_000_000) for identifier,quantity in quantities.items()}
    parts["unaccounted"]=int(remaining*1_000_000)
    for currency,total in sorted(costs.items()):
        apportioned=distribute(total,parts) if not reasons else {}
        category_cost={kind:sum(money_minor(apportioned[item["id"]]) for item in view["dispositions"] if item["disposition"]==kind)
                       for kind in by_kind} if apportioned else {}
        items.append({"currency":currency,"documented_session_cost":money(total) if not reasons else None,
                      "allocated_cost_as_recorded":money(total),"cost_per_unit":ratio(Decimal(total)/100,produced) if not reasons else None,
                      "excluded_milk_cost":money(category_cost["excluded"]) if not reasons else None,
                      "calf_internal_cost":money(category_cost["calf_internal"]) if not reasons else None,
                      "unaccounted_disposition_cost":apportioned.get("unaccounted"),
                      "by_disposition":[{"disposition_id":item["id"],"disposition":item["disposition"],
                                         "quantity":decimal_text(quantities[item["id"]]),"cost":apportioned.get(item["id"])} for item in view["dispositions"]]})
    return {"farm_id":p.farm_id,"as_of":as_of.isoformat(),"session_id":session["id"],"subject_id":session["subject_id"],
            "cost_center_id":session["id"],"measurement_level":session["level"],"species":session["species"],"activity":session["activity"],
            "source":session["source"],"session_ref":session["session_ref"],
            "from_at":session["interval_start"],"until_at":session["interval_end"],"unit":session["unit"],
            "produced_quantity":decimal_text(produced),"excluded_quantity":decimal_text(by_kind["excluded"]),
            "calf_internal_quantity":decimal_text(by_kind["calf_internal"]),"unaccounted_quantity":decimal_text(remaining),
            "status":"computed" if not reasons else "undetermined","reasons":reasons,"by_currency":items,
            "denominator":{"session_id":session["id"],"quantity":decimal_text(produced),"unit":session["unit"]},
            "coverage":dict(coverage,dispositions_complete=view["complete"],complete_production_costs_verified=False),
            "provenance":{"core_evidence_ref":view["cost_evidence_ref"],"milk_correction_ids":[item["id"] for item in view["corrections"]],
                          "allocation_ids":used_allocations,"policies":used_policies,"source_event_ids":sorted(set(used_sources)),
                          "source_correction_event_ids":sorted(set(corrections)),"unmatched_cost_correction_ids":unmatched},
            "cost_scope":"documented_session_allocations","recognizes_revenue":False,"net_profit":None}


def install(app,db,authorize,now,core,supply):
    @app.get("/v1/farms/{farm_id}/reports/milk-cost")
    async def report(farm_id:str,request:Request,session_id:UUID):
        p=await authorize(request,farm_id,"economics.read")
        if core is None or supply is None:
            raise DomainError(503,"EVIDENCE_UNAVAILABLE","خدمات مصادر الدليل غير مهيأة.")
        token=bearer_token(request)
        view=await core.get_milk_reconciliation(token,farm_id,str(session_id))
        try:
            session=view["session"]
            source=await supply.get_production_evidence(token,farm_id,session["interval_start"],session["interval_end"])
            events,coverage=projection(db,p,source)
            result=calculate(p,now(),view,events,coverage,allocations(db,p))
        except (KeyError,ValueError,TypeError,InvalidOperation) as error:
            raise protocol_error() from error
        if await authorize(request,farm_id,"economics.read")!=p:
            raise DomainError(403,"AUTHORITY_CHANGED","تغير نطاق الجلسة أثناء قراءة الدليل.")
        return result

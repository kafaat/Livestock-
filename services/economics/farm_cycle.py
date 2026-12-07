"""Finite C09 period view over owner facts, never a parallel general ledger."""
from decimal import Decimal, InvalidOperation, localcontext
import json
from typing import Literal

from fastapi import Request

from common.api import DomainError, bearer_token
from services.economics.app import Activity, Species, money, money_minor, timestamp
from services.economics.costing import allocations, expense_sources
from services.economics.evidence import protocol_error
from services.economics.operational_report import cost_lines, feeding_summary
from services.economics.production import decimal_text, projection

SPECIES={"goat","sheep","cattle"}
ACTIVITIES={"dairy","meat","breeding","calf_rearing","fattening","maintenance","mixed"}
FINANCIAL_FIELDS={"sale":"recorded_sales","invoice":"recorded_invoices","collection":"cash_collected"}
SCOPE="tenant_id=? AND farm_id=?"


def selected(record,species,activity):
    return (not species or record.get("species")==species) and (not activity or record.get("activity")==activity)


def possibly_selected(record,species,activity):
    return (not species or record.get("species") in {None,species}) and (not activity or record.get("activity") in {None,activity})


def unresolved(record):
    return record.get("species") not in SPECIES or record.get("activity") not in ACTIVITIES


def financial_sources(db,p,start,end):
    with db.transaction(principal=p) as con:
        records=[json.loads(row["record_json"]) for row in con.execute(
            f"SELECT record_json FROM financial_history WHERE {SCOPE} ORDER BY recorded_at,id",(p.tenant_id,p.farm_id))]
    reversals={record["reverses_id"]:record for record in records if record["kind"]=="reversal"}
    lines=[]
    references=[]
    for record in records:
        if record["kind"]=="reversal" or not start<=timestamp(record["occurred_at"])<end:
            continue
        reversal=reversals.get(record["id"])
        if record["kind"]=="reference":
            references.append({"record_id":record["id"],"reference":record["reference"],"ledger_owner":record["ledger_owner"],
                               "status":"reversed" if reversal else "active","reversal_id":reversal["id"] if reversal else None})
            continue
        lines.append({"record_id":record["id"],"kind":record["kind"],"currency":record["currency"],
            "species":record.get("species"),"activity":record.get("activity"),"occurred_at":record["occurred_at"],
            "recorded_at":record["recorded_at"],"ledger_owner":record["ledger_owner"],"reference":record["reference"],
            "invoice_id":record.get("invoice_id"),"amount":record["amount"],
            "net_amount":"0.00" if reversal else record["amount"],"status":"reversed" if reversal else "active",
            "reversal_id":reversal["id"] if reversal else None,"reversed_at":reversal["occurred_at"] if reversal else None})
    return lines,references


def qualified_cost_lines(events,stored,feeds,start,end,core):
    lines,reviews,unmatched=cost_lines(events,stored,feeds,start,end,core["operational"]["known_plans"])
    sessions={session["id"]:session for session in core["known_sessions"]}
    sources,_=expense_sources(events)
    invalid={}
    for allocation,policy in stored:
        if policy is None:
            continue
        for center in policy["centers"]:
            reason=None
            if center.get("species") not in SPECIES or center.get("activity") not in ACTIVITIES:
                reason="allocation_dimensions_unqualified"
            session=sessions.get(center["center_id"])
            if session and (center.get("species")!=session["species"] or center.get("activity")!=session["activity"]
                    or not timestamp(session["interval_start"])<=timestamp(policy["period_start"])<timestamp(policy["period_end"])<=timestamp(session["interval_end"])):
                reason="allocation_session_dimensions_mismatch"
            for allocated in allocation["sources"]:
                source=sources.get(allocated["event_id"])
                if source is None or not start<=timestamp(source["event"]["occurred_at"])<end:
                    continue
                source_reason=reason
                if session and session["level"]=="individual" and source["event"]["event_type"]=="feed_issue.recorded" and (
                        source["event"]["payload"]["issue"]["animal_id"]!=session["subject_id"]):
                    source_reason="allocation_target_mismatch"
                if source_reason:
                    invalid[allocated["event_id"]]=(allocation["id"],source_reason)
    if invalid:
        lines=[line for line in lines if line["source_event_id"] not in invalid]
        for event_id,(allocation_id,reason) in sorted(invalid.items()):
            source=sources[event_id]
            event,fact=source["event"],source["fact"]
            lines.append({"source_event_id":event_id,"resource_id":event["resource_id"],"expense_kind":fact["field"],
                "currency":fact["currency"],"correction_event_ids":source["correction_event_ids"],"occurred_at":event["occurred_at"],
                "attribution":"unattributed","minor":source["net_minor"],"center_id":None,"species":None,"activity":None})
            if not any(review["source_event_id"]==event_id for review in reviews):
                reviews.append({"allocation_id":allocation_id,"source_event_id":event_id,"status":"requires_review","reason":reason})
    # A projection source occurs once; valid center shares replace it exactly.
    for event_id,source in sources.items():
        if start<=timestamp(source["event"]["occurred_at"])<end:
            amounts=[line["minor"] for line in lines if line["source_event_id"]==event_id]
            if not amounts or sum(amounts)!=source["net_minor"]:
                raise protocol_error()
    return lines,reviews,unmatched


def summaries(lines,documents,coverage,reviews,unmatched,unknown_costs,unknown_documents,*,dimensions,species,activity):
    grouped={}
    for kind,items in (("expenses",lines),("financial",documents)):
        for item in items:
            key=(item.get("species"),item.get("activity"),item["currency"]) if dimensions else (item["currency"],)
            grouped.setdefault(key,{"expenses":[],"financial":[]})[kind].append(item)
    review_ids={review["source_event_id"] for review in reviews}
    review_currencies={line["currency"] for line in [*lines,*unknown_costs] if line["source_event_id"] in review_ids}
    results=[]
    for key,items in sorted(grouped.items(),key=lambda item:tuple(str(value or "") for value in item[0])):
        currency=key[-1]
        expenses,financial=items["expenses"],items["financial"]
        totals={name:sum(line["minor"] for line in expenses if line["attribution"]==name) for name in ("direct","allocated","unattributed")}
        counts={kind:sum(record["kind"]==kind for record in financial) for kind in FINANCIAL_FIELDS}
        values={kind:sum(money_minor(record["net_amount"]) for record in financial if record["kind"]==kind) for kind in FINANCIAL_FIELDS}
        basis=coverage["revenue_basis"]
        reasons=[]
        if not coverage["synchronized"]:
            reasons.append("supply_projection_incomplete")
        if unmatched:
            reasons.append("unmatched_cost_corrections")
        if currency in review_currencies:
            reasons.append("allocation_requires_review")
        target_species,target_activity=(key[0],key[1]) if dimensions else (species,activity)
        contribution_unknowns=[item for item in unknown_costs if item["minor"]!=0]
        contribution_unknowns.extend(item for item in unknown_documents if item["kind"]==basis and money_minor(item["net_amount"])!=0)
        if (dimensions or species or activity) and (any(item["currency"]==currency and possibly_selected(item,target_species,target_activity)
                for item in contribution_unknowns) or (dimensions and (key[0] is None or key[1] is None))):
            reasons.append("unresolved_dimension_attribution")
        if not counts[basis]:
            reasons.append("recorded_revenue_missing")
        if not expenses:
            reasons.append("confirmed_expense_missing")
        row={"currency":currency,**{FINANCIAL_FIELDS[kind]:money(values[kind]) if counts[kind] else None for kind in FINANCIAL_FIELDS},
             "financial_record_counts":counts,"reversed_record_counts":{kind:sum(record["kind"]==kind and record["status"]=="reversed" for record in financial) for kind in FINANCIAL_FIELDS},
             "recorded_revenue":money(values[basis]) if counts[basis] else None,
             "direct_expense":money(totals["direct"]) if expenses else None,
             "allocated_expense":money(totals["allocated"]) if expenses else None,
             "unattributed_expense":money(totals["unattributed"]) if expenses else None,
             "documented_expense":money(sum(totals.values())) if expenses else None,
             "documented_contribution":money(values[basis]-sum(totals.values())) if not reasons else None,
             "contribution_scope":"selected_documented_revenue_less_selected_confirmed_expenses",
             "contribution_status":"computed_documented_subset" if not reasons else "undetermined",
             "contribution_reasons":sorted(set(reasons)),"net_profit":None}
        if dimensions:
            row.update(species=key[0],activity=key[1])
        results.append(row)
    return results


def milk_summary(views,start,end):
    groups={}
    levels={}
    units={}
    for view in views:
        session=view["session"]
        key=(session["species"],session["activity"],session["level"],session["unit"])
        groups.setdefault(key,[]).append(view)
        levels.setdefault(key[:2],set()).add(session["level"])
        units.setdefault(key[:2],set()).add(session["unit"])
    result=[]
    for key,items in sorted(groups.items()):
        produced=remaining=Decimal(0)
        dispositions={kind:Decimal(0) for kind in ("sold","delivered","calf_internal","excluded")}
        reasons=set()
        sessions=[]
        intervals={}
        for view in items:
            session=view["session"]
            left,right=timestamp(session["interval_start"]),timestamp(session["interval_end"])
            if not start<=left<right<=end:
                reasons.add("session_crosses_report_period")
            intervals.setdefault(session["subject_id"],[]).append((left,right))
            with localcontext() as context:
                context.prec=180
                quantity,unaccounted=Decimal(view["produced_quantity"]),Decimal(view["unaccounted_quantity"])
                values=[Decimal(item["effective_quantity"]) for item in view["dispositions"]]
                if (quantity<0 or unaccounted<0 or any(value<0 for value in values)
                        or sum(values,Decimal(0))+unaccounted!=quantity or view["complete"]!=(unaccounted==0)):
                    raise protocol_error()
                produced+=quantity
                remaining+=unaccounted
                for disposition in view["dispositions"]:
                    dispositions[disposition["disposition"]]+=Decimal(disposition["effective_quantity"])
            sessions.append({"session_id":session["id"],"subject_id":session["subject_id"],"session_ref":session["session_ref"],
                "from_at":session["interval_start"],"until_at":session["interval_end"],"unit":session["unit"],
                "measurement_level":session["level"],"effective_produced_quantity":view["produced_quantity"],
                "source":session["source"],"calibration_ref":session.get("calibration_ref"),"version":view["version"],
                "dispositions_complete":view["complete"],"evidence_ref":view["cost_evidence_ref"]})
        for spans in intervals.values():
            ordered=sorted(spans)
            if any(left<previous_end for (_,previous_end),(left,_) in zip(ordered,ordered[1:])):
                reasons.add("overlapping_session_intervals")
        if len(levels[key[:2]])>1:
            reasons.add("multiple_measurement_levels")
        if len(units[key[:2]])>1:
            reasons.add("multiple_units_not_converted")
        quantity_ready="session_crosses_report_period" not in reasons
        result.append({"species":key[0],"activity":key[1],"measurement_level":key[2],"unit":key[3],
            "sum_documented_produced_quantity":decimal_text(produced) if quantity_ready else None,
            "sum_documented_unaccounted_quantity":decimal_text(remaining) if quantity_ready else None,
            "documented_dispositions":{kind:decimal_text(value) if quantity_ready else None for kind,value in dispositions.items()},
            "session_count":len(sessions),"sessions":sessions,"reasons":sorted(reasons),
            "quantity_scope":"sum_of_documented_sessions_not_verified_farm_total",
            "verified_unique_farm_production":None,"additive_across_measurement_levels":False,
            "headcounts_additive":False,"per_head_production":None,"recognizes_revenue":False,
            "correction_ids":sorted(item["id"] for view in items for item in view["corrections"]),
            "denominator":{"measurement_level":key[2],"documented_session_count":len(sessions),"unique_farm_headcount":None}})
    return result


def install(app,db,authorize,now,core,supply):
    @app.get("/v1/farms/{farm_id}/reports/farm-cycle")
    async def report(farm_id:str,request:Request,from_at:str,until_at:str,revenue_basis:Literal["sale","invoice"],
                     species:Species|None=None,activity:Activity|None=None):
        p=await authorize(request,farm_id,"economics.read")
        if set(request.query_params)-{"from_at","until_at","revenue_basis","species","activity"}:
            raise DomainError(422,"UNSUPPORTED_REPORT_QUERY","التقرير يقبل الفترة وأساس الإيراد والنوع والنشاط فقط.")
        try:
            start,end=timestamp(from_at),timestamp(until_at)
            if start>=end or end>now():
                raise ValueError
        except (ValueError,TypeError,OverflowError):
            raise DomainError(422,"INVALID_PERIOD","يلزم نطاق زمني موجب لا يمتد إلى المستقبل لقراءة الدورة الفعلية.")
        if core is None or supply is None:
            raise DomainError(503,"EVIDENCE_UNAVAILABLE","خدمات مصادر الدليل غير مهيأة.")
        token=bearer_token(request)
        try:
            observed=await core.get_farm_cycle_evidence(token,farm_id,from_at,until_at)
            source=await supply.get_production_evidence(token,farm_id,from_at,until_at)
            events,coverage=projection(db,p,source)
            all_lines,reviews,unmatched=qualified_cost_lines(events,allocations(db,p),source["feedings"],start,end,observed)
            all_financial,external=financial_sources(db,p,start,end)
            lines=[line for line in all_lines if selected(line,species,activity)]
            documents=[record for record in all_financial if selected(record,species,activity)]
            unknown_costs=[line for line in all_lines if unresolved(line) and possibly_selected(line,species,activity)]
            unknown_documents=[record for record in all_financial if unresolved(record) and possibly_selected(record,species,activity)]
            feeds=[feed for feed in source["feedings"] if selected(feed,species,activity)]
            milk=[view for view in observed["milk"] if selected(view["session"],species,activity)]
            coverage.update(pending_tail_sequences=max(0,coverage["source_supply_sequence"]-coverage["last_confirmed_supply_sequence"]),
                revenue_basis=revenue_basis,financial_records_scope="complete_local_operational_snapshot",
                core_read_scope=observed["read_scope"],full_operating_costs_verified=False,full_revenues_verified=False,
                matching_feeding_count=len(feeds),selected_expense_lines=len(lines),
                distinct_selected_expense_sources=len({line["source_event_id"] for line in lines}),
                excluded_by_filters_expense_lines=len(all_lines)-len(lines),selected_financial_records=len(documents),
                excluded_by_filters_financial_records=len(all_financial)-len(documents),
                unattributed_source_count=len({line["source_event_id"] for line in unknown_costs}),
                unattributed_financial_record_count=len(unknown_documents))
            def public_expense(line):
                return dict({key:value for key,value in line.items() if key!="minor"},amount=money(line["minor"]))
            arguments=(lines,documents,coverage,reviews,unmatched,unknown_costs,unknown_documents)
            result={"farm_id":p.farm_id,"as_of":now().isoformat(),"from_at":from_at,"until_at":until_at,
                "filters":{"species":species,"activity":activity},"revenue_basis":revenue_basis,
                "status":"incomplete_source_coverage" if not coverage["synchronized"] or unmatched else
                    "documented_subset_requires_attribution_review" if reviews or unknown_costs or unknown_documents else "documented_subset",
                "by_currency":summaries(*arguments,dimensions=False,species=species,activity=activity),
                "by_species_activity":summaries(*arguments,dimensions=True,species=species,activity=activity),
                "expense_sources":[public_expense(line) for line in lines],"financial_sources":documents,
                "unattributed_evidence":{"expenses":[public_expense(line) for line in unknown_costs],"financial_records":unknown_documents,
                                         "scope":"possible_selected_dimensions_remain_unresolved"},
                "feeding_by_species_activity":feeding_summary(feeds,{item["id"]:item for item in source["feed_issues"]},start,end),
                "milk_by_species_activity":milk_summary(milk,start,end),"allocation_reviews":reviews,
                "external_erp_references":external,"unmatched_cost_correction_ids":unmatched,"coverage":coverage,
                "denominators":{"headcounts_additive":False,"per_head_contribution":None,
                    "basis":"each_observation_retains_its_individual_or_group_snapshot;milk_keeps_session_level_and_unit"},
                "provenance":{"supply_source_event_ids":sorted({line["source_event_id"] for line in lines}),
                    "correction_event_ids":sorted({identifier for line in lines for identifier in line["correction_event_ids"]}),
                    "allocation_ids":sorted({line["allocation_id"] for line in lines if line.get("allocation_id")}),
                    "financial_record_ids":[record["record_id"] for record in documents],
                    "financial_reversal_ids":sorted(record["reversal_id"] for record in documents if record["reversal_id"])},
                "cost_scope":"selected_confirmed_expenses_with_allocations_replacing_sources",
                "corrections":"restated_to_original_expense_or_financial_record_period",
                "milk_disposition_timing":"session_bound_latest_records_not_period_cash_or_sales",
                "acquisition_treatment":"not_an_expense","ledger_owner":"local_operational","net_profit":None}
        except (KeyError,ValueError,TypeError,InvalidOperation) as error:
            raise protocol_error() from error
        if await authorize(request,farm_id,"economics.read")!=p:
            raise DomainError(403,"AUTHORITY_CHANGED","تغير نطاق الجلسة أثناء قراءة الدليل.")
        return result

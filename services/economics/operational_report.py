"""Matched-period operational evidence with separate dimensions and denominators."""
from decimal import Decimal, InvalidOperation
from uuid import UUID

from fastapi import Request

from common.api import DomainError, bearer_token
from services.economics.app import Activity, Species, money, money_minor, timestamp
from services.economics.costing import allocations, expense_sources
from services.economics.evidence import protocol_error
from services.economics.production import add_decimal, decimal_text, feeding_provenance, projection


def matching_plans(feed,plans):
    result=[]
    for plan in plans:
        if feed.get("group_id")!=plan["group_id"]:
            continue
        if feed.get("interval_start") and feed.get("interval_end"):
            matched=(timestamp(plan["starts_at"])<=timestamp(feed["interval_start"])
                     and timestamp(feed["interval_end"])<=timestamp(plan["ends_at"]))
        else:
            matched=timestamp(plan["starts_at"])<=timestamp(feed["occurred_at"])<timestamp(plan["ends_at"])
        if matched:
            result.append(plan["id"])
    return result


def feeding_summary(feeds,current,start,end):
    groups={}
    for feed in feeds:
        level="group" if feed.get("group_id") else "individual"
        groups.setdefault((feed["species"],feed["activity"],level),[]).append(feed)
    result=[]
    for (species,activity,level),items in sorted(groups.items()):
        reasons=set()
        intervals={}
        consumed=dm=Decimal(0)
        measured=0
        denominators=[]
        for feed in items:
            left,right=feed.get("interval_start"),feed.get("interval_end")
            if not left or not right or not start<=timestamp(left)<timestamp(right)<=end:
                reasons.add("unmatched_measurement_period")
            else:
                intervals.setdefault(feed.get("group_id") or feed["animal_id"],[]).append((timestamp(left),timestamp(right)))
            if feed.get("coverage")!="complete_interval":
                reasons.add("partial_measurement_coverage")
            if feed.get("measurement_basis")!="measured_mass_balance" or feed.get("consumed_kg") is None:
                reasons.add("consumption_not_measured")
            else:
                consumed=add_decimal(consumed,feed["consumed_kg"])
                measured+=1
            if feed.get("consumed_dm_kg") is None or not (feed.get("ration_evidence") or {}).get("analysis"):
                reasons.add("dry_matter_analysis_missing")
            else:
                dm=add_decimal(dm,feed["consumed_dm_kg"])
            for identifier in feed.get("feed_issue_ids") or []:
                issue=current.get(identifier)
                if not issue or issue["state"]!="active" or issue.get("correction_ids") or Decimal(issue["returned_quantity_kg"])!=0:
                    reasons.add("linked_issue_corrected_or_missing")
            snap=feed.get("group_snapshot")
            denominators.append({"feeding_id":feed["id"],"measurement_level":level,
                "subject_id":feed.get("group_id") or feed.get("animal_id"),"headcount":snap.get("total_headcount") if snap and snap.get("complete") else 1 if level=="individual" else None,
                "snapshot_at":snap.get("as_of") if snap else None,"snapshot_version":snap.get("version") if snap else None})
        for spans in intervals.values():
            ordered=sorted(spans)
            if any(left<previous_end for (_,previous_end),(left,_) in zip(ordered,ordered[1:])):
                reasons.add("overlapping_measurement_intervals")
        consumption_reasons=reasons-{"dry_matter_analysis_missing"}
        result.append({"species":species,"activity":activity,"measurement_level":level,"unit":"kg",
            "feeding_event_count":len(items),"measured_mass_balance_count":measured,
            "consumed_kg":decimal_text(consumed) if not consumption_reasons else None,
            "consumed_dm_kg":decimal_text(dm) if not reasons else None,"reasons":sorted(reasons),
            "feeding_ids":[feed["id"] for feed in items],"denominators":denominators,
            "feeding_evidence":feeding_provenance(items),
            "per_head_consumption":None,"headcounts_additive":False})
    return result


def cost_lines(events,stored,feeds,start,end,plans):
    sources,unmatched=expense_sources(events)
    assigned={source["event_id"]:(allocation,policy,source) for allocation,policy in stored for source in allocation["sources"]}
    lines=[]
    reviews=[]
    for event_id,source in sources.items():
        event,fact=source["event"],source["fact"]
        if not start<=timestamp(event["occurred_at"])<end:
            continue
        base={"source_event_id":event_id,"resource_id":event["resource_id"],"expense_kind":fact["field"],
              "currency":fact["currency"],"correction_event_ids":source["correction_event_ids"],"occurred_at":event["occurred_at"]}
        if event_id in assigned:
            allocation,policy,allocated=assigned[event_id]
            referenced={plan["id"]:plan for plan in plans}
            dimensions_match=policy is not None and all(
                center["center_id"] not in referenced or (
                    timestamp(referenced[center["center_id"]]["starts_at"])<=timestamp(policy["period_start"])
                    and timestamp(policy["period_end"])<=timestamp(referenced[center["center_id"]]["ends_at"])
                    and center.get("species")==referenced[center["center_id"]].get("group_snapshot",{}).get("species"))
                for center in policy["centers"])
            valid=(policy is not None and start<=timestamp(policy["period_start"])<timestamp(policy["period_end"])<=end
                   and not source["correction_event_ids"] and source["payload_hash"]==allocated["payload_hash"] and dimensions_match)
            if valid:
                for center in policy["centers"]:
                    lines.append(dict(base,attribution="allocated",minor=money_minor(allocated["by_center"][center["center_id"]]),
                        center_id=center["center_id"],species=center.get("species"),activity=center.get("activity"),allocation_id=allocation["id"],
                        policy_id=policy["id"],policy_version=policy["version"],basis=policy["basis"]))
                continue
            reviews.append({"allocation_id":allocation["id"],"source_event_id":event_id,"status":"requires_review",
                            "reason":"source_corrected" if source["correction_event_ids"] else "allocation_plan_dimensions_mismatch" if not dimensions_match
                            else "allocation_period_or_source_mismatch"})
        matching=[feed for feed in feeds if event["resource_id"] in (feed.get("feed_issue_ids") or [])]
        if event_id not in assigned and len(matching)==1 and event["event_type"]=="feed_issue.recorded":
            feed=matching[0]
            lines.append(dict(base,attribution="direct",minor=source["net_minor"],center_id=event["payload"]["issue"]["animal_id"],
                              species=feed["species"],activity=feed["activity"],feeding_id=feed["id"]))
        else:
            lines.append(dict(base,attribution="unattributed",minor=source["net_minor"],center_id=None,species=None,activity=None))
    return lines,reviews,unmatched


def cost_summary(lines,dimensions=False):
    groups={}
    for line in lines:
        key=(line["species"],line["activity"],line["currency"]) if dimensions else (line["currency"],)
        totals=groups.setdefault(key,{"direct":0,"allocated":0,"unattributed":0})
        totals[line["attribution"]]+=line["minor"]
    result=[]
    for key,totals in sorted(groups.items(),key=lambda item:tuple(str(value or "") for value in item[0])):
        row={"currency":key[-1],"direct_expense":money(totals["direct"]),"allocated_expense":money(totals["allocated"]),
             "unattributed_expense":money(totals["unattributed"]),"documented_expense":money(sum(totals.values()))}
        if dimensions:
            row.update(species=key[0],activity=key[1])
        result.append(row)
    return result


def plan_reports(core,feeds,lines,start,end):
    result=[]
    for plan in core["plans"]:
        tasks=[task for task in core["tasks"] if task["plan_id"]==plan["id"]]
        task_ids={task["id"] for task in tasks}
        executed=[item for item in core["executions"] if item["task_id"] in task_ids]
        latest={}
        for item in sorted(executed,key=lambda item:(timestamp(item["occurred_at"]),item["recorded_at"],item["id"])):
            latest[item["task_id"]]=item
        assigned=[]
        for item in core["assignments"]:
            if item["plan_id"]!=plan["id"]:
                continue
            delta=min(end,timestamp(item["ends_at"]))-max(start,timestamp(item["effective_at"]))
            duration=Decimal(delta.days*86400+delta.seconds)+Decimal(delta.microseconds)/1_000_000
            assigned.append({"assignment_id":item["id"],"source":item["source"],"observed_headcount":item.get("observed_headcount"),
                             "recorded_assignment_duration_seconds":decimal_text(duration),"from_at":item["effective_at"],"until_at":item["ends_at"]})
        matching=[feed for feed in feeds if matching_plans(feed,core["plans"])==[plan["id"]]]
        ambiguous=[feed["id"] for feed in feeds if plan["id"] in matching_plans(feed,core["plans"]) and len(matching_plans(feed,core["plans"]))>1]
        cost=[line for line in lines if line["center_id"]==plan["id"]]
        snapshot=plan["group_snapshot"]
        missing=[]
        if not assigned:
            missing.append("assignment_evidence_missing")
        if not executed:
            missing.append("task_execution_evidence_missing")
        if not matching:
            missing.append("matched_group_feeding_missing")
        if not cost:
            missing.append("plan_cost_allocation_missing")
        if ambiguous:
            missing.append("ambiguous_plan_feeding_match")
        result.append({"plan_id":plan["id"],"group_id":plan["group_id"],"species":snapshot["species"],"pasture":plan["pasture"],
            "from_at":plan["starts_at"],"until_at":plan["ends_at"],"source":plan["source"],"assessment":"undetermined",
            "missing_inputs":plan["missing_inputs"],"missing_evidence":missing,
            "environment_sources":{name:plan.get(name) for name in ("weather_ref","water_ref","dry_matter_ref")},
            "pasture_dry_matter_kg":None,"denominator":{"measurement_level":"group_snapshot","group_id":plan["group_id"],
                "total_headcount":snapshot["total_headcount"] if snapshot["complete"] else None,"complete":snapshot["complete"],
                "as_of":snapshot["as_of"],"version":snapshot["version"]},
            "recorded_assignments":assigned,"execution":{"task_count":len(tasks),"tasks_with_execution":len(latest),
                "completed_tasks":sum(item["outcome"]=="completed" for item in latest.values()),"execution_ids":[item["id"] for item in executed],
                "actual_grazing_duration_seconds":None,"outcomes":[{"task_id":task_id,"outcome":item["outcome"],"source":item["source"],
                    "occurred_at":item["occurred_at"]} for task_id,item in sorted(latest.items())]},
            "feeding_ids":[feed["id"] for feed in matching],"ambiguous_feeding_ids":ambiguous,
            "allocation_ids":sorted({line["allocation_id"] for line in cost if line.get("allocation_id")}),"by_currency":cost_summary(cost)})
    return result


def install(app,db,authorize,now,core,supply):
    @app.get("/v1/farms/{farm_id}/reports/operations")
    async def report(farm_id:str,request:Request,from_at:str,until_at:str,plan_id:UUID|None=None,species:Species|None=None,activity:Activity|None=None):
        p=await authorize(request,farm_id,"economics.read")
        try:
            start,end=timestamp(from_at),timestamp(until_at)
            if start>=end or end>now():
                raise ValueError
        except (ValueError,TypeError,OverflowError):
            raise DomainError(422,"INVALID_PERIOD","يلزم نطاق زمني موجب لا يمتد إلى المستقبل لقراءة التنفيذ الفعلي.")
        if core is None or supply is None:
            raise DomainError(503,"EVIDENCE_UNAVAILABLE","خدمات مصادر الدليل غير مهيأة.")
        token=bearer_token(request)
        try:
            observed=await core.get_operational_evidence(token,farm_id,from_at,until_at,plan_id=str(plan_id) if plan_id else None)
            source=await supply.get_production_evidence(token,farm_id,from_at,until_at)
            events,coverage=projection(db,p,source)
            stored=allocations(db,p)
            all_lines,reviews,unmatched=cost_lines(events,stored,source["feedings"],start,end,observed["known_plans"])
            lines=[line for line in all_lines if (not species or line["species"]==species)
                   and (not activity or line["activity"]==activity) and (not plan_id or line["center_id"]==str(plan_id))]
            dimension_feeds=[feed for feed in source["feedings"] if (not species or feed["species"]==species)
                             and (not activity or feed["activity"]==activity)]
            feeds=[feed for feed in dimension_feeds if not plan_id or matching_plans(feed,observed["plans"])==[str(plan_id)]]
            current={item["id"]:item for item in source["feed_issues"]}
            plans=plan_reports(observed,dimension_feeds,lines,start,end)
            if plan_id:
                plans=[plan for plan in plans if plan["plan_id"]==str(plan_id)]
            if species:
                plans=[plan for plan in plans if plan["species"]==species]
            groups=feeding_summary(feeds,current,start,end)
            result={"farm_id":p.farm_id,"as_of":now().isoformat(),"from_at":from_at,"until_at":until_at,
                "filters":{"plan_id":str(plan_id) if plan_id else None,"species":species,"activity":activity},
                "status":"documented_evidence" if coverage["synchronized"] and not unmatched else "incomplete_source_coverage",
                "plans":plans,"feeding_by_species_activity":groups,"by_currency":cost_summary(lines),
                "costs_by_species_activity":cost_summary(lines,dimensions=True),
                "expense_sources":[dict({key:value for key,value in line.items() if key!="minor"},amount=money(line["minor"])) for line in lines],
                "allocation_reviews":reviews,"unmatched_cost_correction_ids":unmatched,
                "coverage":dict(coverage,matching_feeding_count=len(feeds),selected_expense_lines=len(lines),
                    excluded_by_filters_expense_lines=len(all_lines)-len(lines),full_operating_costs_verified=False,
                    unattributed_source_count=len({line["source_event_id"] for line in all_lines if line["attribution"]=="unattributed"})),
                "denominators":{"headcounts_additive":False,"per_head_consumption":None,
                                "basis":"each_observation_retains_its_individual_or_group_snapshot"},
                "provenance":{"supply_source_event_ids":sorted({line["source_event_id"] for line in lines}),
                    "correction_event_ids":sorted({identifier for line in lines for identifier in line["correction_event_ids"]}),
                    "allocation_ids":sorted({line["allocation_id"] for line in lines if line.get("allocation_id")})},
                "cost_scope":"selected_confirmed_expenses_with_allocations_replacing_sources",
                "corrections":"restated_to_original_expense_period","acquisition_treatment":"not_an_expense","net_profit":None}
        except (KeyError,ValueError,TypeError,InvalidOperation) as error:
            raise protocol_error() from error
        if await authorize(request,farm_id,"economics.read")!=p:
            raise DomainError(403,"AUTHORITY_CHANGED","تغير نطاق الجلسة أثناء قراءة الدليل.")
        return result

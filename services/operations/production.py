"""Owner-verified feeding links and read-only production evidence snapshots."""
import json
from uuid import UUID

from fastapi import Request

from common.api import DomainError
from services.operations.app import issue_result, parse_time, quantity_text, money_text, scaled_decimal
from services.operations.supply import returned_totals

SCOPE = "tenant_id=? AND farm_id=?"


def linked_issues(con,p,body):
    if not body.feed_issue_ids:
        return []
    scope=(p.tenant_id,p.farm_id)
    linked=set()
    for row in con.execute(f"SELECT record_json FROM feedings WHERE {SCOPE}",scope):
        linked.update(json.loads(row["record_json"]).get("feed_issue_ids") or [])
    if linked.intersection(body.feed_issue_ids):
        raise DomainError(409,"ISSUE_ALREADY_LINKED","سبق ربط الصرف بقياس تغذية محفوظ.")
    result=[]
    for identifier in body.feed_issue_ids:
        row=con.execute(f"SELECT * FROM feed_issues WHERE {SCOPE} AND id=?",(*scope,identifier)).fetchone()
        if row is None:
            raise DomainError(404,"FEED_ISSUE_NOT_FOUND","صرف العلف غير موجود في المزرعة الحالية.")
        returned,_=returned_totals(con,p,identifier)
        if (row["animal_id"]!=body.animal_id or row["state"]!="active" or returned
                or not parse_time(body.interval_start)<=parse_time(row["occurred_at"])<parse_time(body.interval_end)):
            raise DomainError(422,"FEEDING_ISSUE_MISMATCH","الهدف أو الفترة أو حالة الصرف لا تطابق دليل التغذية.")
        result.append(issue_result(row))
    provided=scaled_decimal(body.provided,6 if body.unit=="kg" else 3,positive=False)
    if sum(scaled_decimal(item["quantity_kg"],6,positive=False) for item in result)!=provided:
        raise DomainError(422,"FEEDING_MASS_MISMATCH","كتلة الصرف المربوط لا تطابق الكمية المقدمة المقاسة.")
    return result


def install(app,db,authorize,current_time):
    @app.get("/v1/farms/{farm_id}/production-evidence")
    async def evidence(farm_id:str,request:Request,from_at:str,until_at:str,
                       animal_id:UUID|None=None,group_id:UUID|None=None):
        _,p=await authorize(request,farm_id,"operations.read")
        try:
            start,end=parse_time(from_at),parse_time(until_at)
            if start>=end or (animal_id is not None and group_id is not None):
                raise ValueError
        except (ValueError,TypeError,OverflowError):
            raise DomainError(422,"INVALID_PERIOD","يلزم نطاق زمني موجب وهدف واحد اختياري.")
        scope=(p.tenant_id,p.farm_id)
        animal,group=str(animal_id) if animal_id else None,str(group_id) if group_id else None
        feedings=[]
        issues=[]
        with db.transaction(principal=p) as con:
            for row in con.execute(f"SELECT record_json FROM feedings WHERE {SCOPE} ORDER BY id",scope):
                feed=json.loads(row["record_json"])
                if (animal and feed.get("animal_id")!=animal) or (group and feed.get("group_id")!=group):
                    continue
                left,right=feed.get("interval_start"),feed.get("interval_end")
                included=(parse_time(left)<end and parse_time(right)>start) if left and right else start<=parse_time(feed["occurred_at"])<end
                if not included:
                    continue
                ration=con.execute(f"SELECT record_json FROM ration_versions WHERE {SCOPE} AND id=? AND version=?",
                                   (*scope,feed["ration_id"],feed["ration_version"])).fetchone()
                feed["ration_evidence"]=json.loads(ration["record_json"]) if ration else None
                feedings.append(feed)
                if len(feedings)>1000:
                    raise DomainError(413,"EVIDENCE_LIMIT","ضيّق الفترة أو حدد الهدف لقراءة الدليل كاملًا.")
            linked={identifier for feed in feedings for identifier in feed.get("feed_issue_ids") or []}
            for row in con.execute(f"SELECT * FROM feed_issues WHERE {SCOPE} ORDER BY occurred_at,id",scope):
                if animal and row["animal_id"]!=animal:
                    continue
                if row["id"] not in linked and not (group is None and start<=parse_time(row["occurred_at"])<end):
                    continue
                issue=issue_result(row)
                returned,cost=returned_totals(con,p,row["id"])
                issue.update(returned_quantity_kg=quantity_text(returned),returned_cost=money_text(cost))
                issue["correction_ids"]=[r["id"] for r in con.execute(
                    f"SELECT id FROM supply_movements WHERE {SCOPE} AND issue_id=? ORDER BY id",(*scope,row["id"]))]
                issues.append(issue)
                if len(issues)>1000:
                    raise DomainError(413,"EVIDENCE_LIMIT","ضيّق الفترة أو حدد الهدف لقراءة الدليل كاملًا.")
            last=con.execute("SELECT source_sequence,event_id,payload_hash FROM domain_outbox "
                             f"WHERE {SCOPE} AND producer='supply-service' ORDER BY source_sequence DESC LIMIT 1",scope).fetchone()
        return {"farm_id":p.farm_id,"producer":"supply-service","from_at":from_at,"until_at":until_at,
                "as_of":current_time().isoformat(),"feedings":feedings,"feed_issues":issues,
                "last_sequence":last["source_sequence"] if last else 0,
                "last_event_id":last["event_id"] if last else None,"last_payload_hash":last["payload_hash"] if last else None,
                "coverage":"complete_read_snapshot","measurement_coverage":"reported_per_feeding_interval"}

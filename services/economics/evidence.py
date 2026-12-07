"""Finite read clients. Only deployment configuration supplies service origins."""
import asyncio
import json
from urllib.parse import quote

import httpx

from common.api import DomainError
from common.correlation import current_correlation


def protocol_error():
    return DomainError(503,"EVIDENCE_PROTOCOL_ERROR","دليل المصدر غير مكتمل أو لا يطابق الهدف المطلوب.")


class _OwnerClient:
    def __init__(self,base_url,*,transport=None,timeout=5):
        self.base_url=base_url.rstrip("/")
        self.transport=transport
        self.timeout=timeout

    async def _read(self,token,farm_id,suffix,params=None):
        headers={"Authorization":"Bearer "+token}
        if current_correlation.get():
            headers["X-Correlation-ID"]=current_correlation.get()
        try:
            async with asyncio.timeout(self.timeout+1),httpx.AsyncClient(base_url=self.base_url,transport=self.transport,
                        timeout=self.timeout,trust_env=False,follow_redirects=False) as client:
                async with client.stream("GET",f"/v1/farms/{quote(farm_id,safe='')}/{suffix}",params=params,headers=headers) as response:
                    if response.status_code in {401,403,404}:
                        raise DomainError(response.status_code,"EVIDENCE_UNAVAILABLE","الدليل غير متاح ضمن الصلاحية والمزرعة الحاليتين.")
                    if response.status_code!=200:
                        raise DomainError(503,"EVIDENCE_UNAVAILABLE","تعذرت قراءة دليل المصدر الآن.")
                    raw=bytearray()
                    async for part in response.aiter_bytes(chunk_size=8192):
                        raw.extend(part)
                        if len(raw)>2_000_000:
                            raise ValueError("Evidence response exceeds bound")
            data=json.loads(raw)
            if not isinstance(data,dict):
                raise ValueError
            return data
        except (httpx.HTTPError,TimeoutError,ValueError,TypeError) as error:
            raise protocol_error() from error


class CoreEvidenceClient(_OwnerClient):
    async def _collection(self,token,farm_id,suffix):
        items=[]
        for offset in range(0,1001,100):
            data=await self._read(token,farm_id,suffix,{"limit":100,"offset":offset})
            page=data.get("items")
            if not isinstance(page,list) or len(page)>100 or any(not isinstance(item,dict) or item.get("farm_id")!=farm_id for item in page):
                raise protocol_error()
            items.extend(page)
            if len(items)>1000:
                raise DomainError(503,"EVIDENCE_LIMIT","دليل المصدر يتجاوز حد التقرير؛ يلزم تضييق نطاق المصدر.")
            if len(page)<100:
                if len({item.get("id") for item in items})!=len(items):
                    raise protocol_error()
                return items
        raise protocol_error()

    async def get_farm_cycle_evidence(self,token,farm_id,from_at,until_at):
        """Finite owner reads; no inferred farm total or cross-owner snapshot."""
        from services.economics.app import timestamp
        start,end=timestamp(from_at),timestamp(until_at)
        plans=await self._collection(token,farm_id,"grazing/plans")
        matching=[plan for plan in plans if timestamp(plan["starts_at"])<end and timestamp(plan["ends_at"])>start]
        if len(matching)>100:
            raise DomainError(503,"EVIDENCE_LIMIT","عدد خطط الفترة يتجاوز حد التقرير؛ ضيّق الفترة.")
        snapshots={}
        for plan in matching:
            when=max(start,timestamp(plan["starts_at"])).isoformat()
            key=(plan["group_id"],when)
            if key not in snapshots:
                snapshot=await self._read(token,farm_id,"groups/"+quote(plan["group_id"],safe="")+"/snapshot",{"as_of":when})
                if (snapshot.get("farm_id")!=farm_id or snapshot.get("group_id")!=plan["group_id"]
                        or snapshot.get("source")!="livestock-core" or timestamp(snapshot.get("as_of"))!=timestamp(when)):
                    raise protocol_error()
                snapshots[key]=snapshot
            plan["group_snapshot"]=snapshots[key]
        sessions=await self._collection(token,farm_id,"milk/sessions")
        selected=[session for session in sessions if timestamp(session["interval_start"])<end
                  and timestamp(session["interval_end"])>start]
        if len(selected)>100:
            raise DomainError(503,"EVIDENCE_LIMIT","عدد جلسات الحليب يتجاوز حد التقرير؛ ضيّق الفترة.")
        reconciliations=[]
        for session in selected:
            view=await self.get_milk_reconciliation(token,farm_id,session["id"])
            if view["session"]!=session:
                raise protocol_error()
            reconciliations.append(view)
        return {"operational":{"known_plans":plans},"known_sessions":sessions,"milk":reconciliations,
                "read_scope":"authorized_bounded_owner_reads_not_atomic_farm_snapshot"}

    async def get_operational_evidence(self,token,farm_id,from_at,until_at,*,plan_id=None):
        from services.economics.app import timestamp
        start,end=timestamp(from_at),timestamp(until_at)
        plans=await self._collection(token,farm_id,"grazing/plans")
        known_plans=plans
        if plan_id and not any(plan["id"]==plan_id for plan in plans):
            raise DomainError(404,"PLAN_NOT_FOUND","خطة الرعي غير موجودة في المزرعة الحالية.")
        # Competing plans stay in the evidence set: selecting one for display
        # cannot establish that an otherwise ambiguous group feed belongs to it.
        plans=[plan for plan in plans if timestamp(plan["starts_at"])<end and timestamp(plan["ends_at"])>start]
        assignments=await self._collection(token,farm_id,"grazing/assignments")
        tasks=await self._collection(token,farm_id,"tasks")
        selected={plan["id"] for plan in plans}
        tasks=[task for task in tasks if task.get("plan_id") in selected]
        if len(tasks)>100:
            raise DomainError(503,"EVIDENCE_LIMIT","عدد مهام الفترة يتجاوز حد التقرير.")
        executions=[]
        for task in tasks:
            page=await self._collection(token,farm_id,"tasks/"+quote(task["id"],safe="")+"/executions")
            if any(item.get("task_id")!=task["id"] for item in page):
                raise protocol_error()
            executions.extend(item for item in page if start<=timestamp(item["occurred_at"])<end)
        snapshots={}
        for plan in plans:
            when=max(start,timestamp(plan["starts_at"])).isoformat()
            key=(plan["group_id"],when)
            if key not in snapshots:
                snapshot=await self._read(token,farm_id,"groups/"+quote(plan["group_id"],safe="")+"/snapshot",{"as_of":when})
                if (snapshot.get("farm_id")!=farm_id or snapshot.get("group_id")!=plan["group_id"]
                        or snapshot.get("source")!="livestock-core" or timestamp(snapshot.get("as_of"))!=timestamp(when)):
                    raise protocol_error()
                snapshots[key]=snapshot
            plan["group_snapshot"]=snapshots[key]
        return {"plans":plans,"known_plans":known_plans,"tasks":tasks,"executions":executions,
                "assignments":[item for item in assignments if item.get("plan_id") in selected
                    and timestamp(item["effective_at"])<end and timestamp(item["ends_at"])>start]}

    async def get_milk_reconciliation(self,token,farm_id,session_id):
        data=await self._read(token,farm_id,"milk/sessions/"+quote(session_id,safe="")+"/reconciliation")
        session=data.get("session",{})
        if (data.get("farm_id")!=farm_id or data.get("session_id")!=session_id
                or not isinstance(session,dict) or session.get("id")!=session_id or session.get("farm_id")!=farm_id
                or session.get("unit") not in {"kg","L"} or data.get("unit")!=session["unit"]
                or type(data.get("complete")) is not bool):
            raise protocol_error()
        for field in ("dispositions","corrections"):
            items=data.get(field)
            if not isinstance(items,list) or len(items)>1000 or any(not isinstance(item,dict) or item.get("session_id")!=session_id
                    or item.get("farm_id")!=farm_id or item.get("unit")!=session["unit"] for item in items):
                raise protocol_error()
        return data

    async def get_animal(self,token,farm_id,animal_id):
        data=await self._read(token,farm_id,"animals/"+quote(animal_id,safe=""))
        if data.get("id")!=animal_id or data.get("farm_id")!=farm_id or data.get("species") not in {"sheep","goat","cattle"}:
            raise protocol_error()
        return data

    async def get_growth(self,token,farm_id,animal_id,first_weight_id,last_weight_id):
        data=await self._read(token,farm_id,"animals/"+quote(animal_id,safe="")+"/growth",
                              {"first_weight_id":first_weight_id,"last_weight_id":last_weight_id})
        if (data.get("animal_id")!=animal_id or data.get("first_weight_id")!=first_weight_id
                or data.get("last_weight_id")!=last_weight_id or data.get("measurement_level")!="individual"
                or data.get("sample_size")!=1 or data.get("status") not in {"computed","undetermined"}):
            raise protocol_error()
        return data


class SupplyEvidenceClient(_OwnerClient):
    async def get_production_evidence(self,token,farm_id,from_at,until_at,*,animal_id=None,group_id=None):
        params={"from_at":from_at,"until_at":until_at}
        if animal_id:
            params["animal_id"]=animal_id
        if group_id:
            params["group_id"]=group_id
        data=await self._read(token,farm_id,"production-evidence",params)
        if (data.get("farm_id")!=farm_id or data.get("producer")!="supply-service"
                or data.get("from_at")!=from_at or data.get("until_at")!=until_at
                or type(data.get("last_sequence")) is not int or data["last_sequence"]<0
                or data.get("coverage")!="complete_read_snapshot"):
            raise protocol_error()
        for field in ("feedings","feed_issues"):
            items=data.get(field)
            if not isinstance(items,list) or len(items)>1000 or any(not isinstance(item,dict) or item.get("farm_id")!=farm_id for item in items):
                raise protocol_error()
            if len({item.get("id") for item in items})!=len(items):
                raise protocol_error()
            if animal_id and any(item.get("animal_id")!=animal_id for item in items):
                raise protocol_error()
        return data

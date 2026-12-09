"""Contract tests with real databases, signed HTTP, and a lost acknowledgement."""
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
import uvicorn

from tests import test_operations as legacy
from services.operations.app import create_app as supply_app


def canon(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()


@contextmanager
def serve(app, *, lifespan="off"):
    sock = socket.socket()
    sock.bind(("127.0.0.1",0))
    server = uvicorn.Server(uvicorn.Config(app,log_level="error",lifespan=lifespan))
    thread = threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
    thread.start()
    try:
        for _ in range(500):
            if server.started:
                break
            time.sleep(.01)
        assert server.started
        yield "http://127.0.0.1:"+str(sock.getsockname()[1])
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()


class EconomicsTests(unittest.IsolatedAsyncioTestCase):
    send = legacy.OperationsTests.send

    async def asyncSetUp(self):
        try:
            from services.economics.app import create_app
        except ModuleNotFoundError:
            self.fail("Economics service factory unavailable")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.key = secrets.token_bytes(40).hex().encode()
        key_file = self.root/"supply.key"
        key_file.write_bytes(self.key)
        key_file.chmod(0o600)
        self.enterContext(patch.dict(os.environ,{"LIVESTOCK_SUPPLY_EVENT_KEY_FILE":str(key_file)}))
        self.access = legacy.AccessDouble()
        self.app = create_app(self.root/"eco.sqlite",self.access)
        self.client = httpx.AsyncClient(base_url="http://economics.test",transport=httpx.ASGITransport(app=self.app))
        self.addAsyncCleanup(self.client.aclose)

    def event(self,**changes):
        return dict(dict(event_id=str(uuid4()),schema_version=1,source_sequence=1,
                         producer="supply-service",tenant_id="tenant-a",farm_id=legacy.FARM,actor_id="owner-a",
                         resource_id="resource-a",aggregate_version=1,operation_id="receipt-stable",
                         event_type="feed_lot.received",occurred_at="2025-01-01T00:00:00Z",
                         recorded_at="2025-01-01T00:00:00Z",
                         payload={"receipt":{"id":"resource-a","farm_id":legacy.FARM,"total_cost":"10.00","currency":"USD"}}),
                    **changes)

    async def post_event(self,event,stamp=None,key=None,producer="supply-service"):
        body = canon(event)
        stamp = str(int(time.time()) if stamp is None else stamp)
        sig = hmac.new(key or self.key,b"POST\n/internal/v1/events\n"+stamp.encode()+b"\n"+body,hashlib.sha256)
        return await self.client.post("/internal/v1/events",content=body,headers={
            "Content-Type":"application/json","X-Event-Timestamp":stamp,"X-Event-Signature":sig.hexdigest(),
            "X-Event-Producer":producer})

    async def summary(self,token=legacy.OWNER):
        r = await self.send("GET",legacy.BASE+"/reports/summary",token=token)
        self.assertEqual(r.status_code,200,r.text)
        return r.json()

    async def test_authenticated_replay_conflict_staleness_and_scope(self):
        e = self.event()
        self.assertEqual((await self.summary())["coverage"]["supply-service"]["status"],"unknown")
        for r in [await self.post_event(e,stamp=20),await self.post_event(e,key=b"x"*32),
                  await self.post_event(dict(e,producer="livestock-core")),
                  await self.post_event(e,producer="unknown")]:
            self.assertIn(r.status_code,{401,403})
        malformed = self.event(payload={"receipt":{"currency":"USD","total_cost":"-100"}})
        self.assertEqual((await self.post_event(malformed)).status_code,422)
        ack = await self.post_event(e)
        self.assertEqual(ack.status_code,200,ack.text)
        self.assertEqual(ack.json()["payload_hash"],hashlib.sha256(canon(e)).hexdigest())
        replay = (await self.post_event(e)).json()
        self.assertEqual(replay,dict(ack.json(),replay=True))
        self.assertEqual((await self.post_event(dict(e,actor_id="other"))).status_code,409)
        self.assertEqual((await self.post_event(dict(e,tenant_id="tenant-b"))).status_code,409)
        report = await self.summary()
        self.assertEqual(report["coverage"]["supply-service"]["status"],"stale")
        self.assertEqual(report["by_currency"][0]["acquisition_cost"],"10.00")
        self.assertEqual((await self.summary(legacy.OTHER_TENANT))["by_currency"],[])

    async def test_lost_http_response_after_persistence_retries_exactly_once(self):
        app = self.app
        count = 0

        async def lost_ack(scope,receive,send):
            nonlocal count
            count += 1
            if count == 1:
                async def corrupt(message):
                    if message["type"]=="http.response.start":
                        message = dict(message,status=503)
                    await send(message)
                return await app(scope,receive,corrupt)
            return await app(scope,receive,send)

        supply = supply_app(self.root/"supply.sqlite",self.access,legacy.HerdDouble(self.access))
        async with httpx.AsyncClient(base_url="http://supply.test",transport=httpx.ASGITransport(app=supply)) as c:
            r = await self.send("POST",legacy.BASE+"/feed-lots",legacy.OperationsTests.lot_body(self),client=c)
            self.assertEqual(r.status_code,201,r.text)
            events = await self.send("GET",legacy.BASE+"/outbox",client=c)
            event_id = events.json()["items"][0]["envelope"]["event_id"]
            with serve(lost_ack) as origin, patch.dict(os.environ,{"LIVESTOCK_ECONOMICS_URL":origin}):
                path = legacy.BASE+"/outbox/dispatch"
                r = await self.send("POST",path,{"event_id":event_id},client=c)
                self.assertEqual(r.status_code,503,r.text)
                self.assertEqual((await self.summary())["by_currency"][0]["acquisition_cost"],"23.45")
                retried = await self.send("POST",path,{"event_id":event_id},client=c)
                self.assertEqual(retried.status_code,200,retried.text)
                self.assertEqual(retried.json()["attempts"],2)
                self.assertTrue(retried.json()["acknowledged_at"])
                self.assertEqual((await self.summary())["by_currency"][0]["acquisition_cost"],"23.45")

    async def test_invoice_partial_collection_erp_reference_and_reversal(self):
        path = legacy.BASE+"/financial-records"
        invoice = {"kind":"invoice","currency":"SAR","amount":"100.01","reference":"INV-1",
                   "occurred_at":"2025-01-01T00:00:00Z","species":"goat","activity":"dairy",
                   "ledger_owner":"local_operational"}
        wrote = await self.send("POST",path,invoice,key="invoice-retry")
        self.assertEqual(wrote.status_code,201,wrote.text)
        self.assertEqual(wrote.json().get("farm_id"),legacy.FARM)
        parent = wrote.json()["id"]
        self.assertEqual((await self.send("POST",path,invoice,key="invoice-retry")).json()["id"],parent)
        self.assertEqual((await self.send("POST",path,dict(invoice,amount="20.00"),key="invoice-retry")).status_code,409)
        self.assertEqual((await self.summary())["by_currency"][0]["cash_collected"],"0.00")
        collection = dict(invoice,kind="collection",invoice_id=parent,amount="65.00",reference="receipt-1")
        self.assertEqual((await self.send("POST",path,collection,token=legacy.OTHER_TENANT)).status_code,404)
        collected = await self.send("POST",path,collection)
        self.assertEqual(collected.status_code,201,collected.text)
        self.assertEqual((await self.send("POST",path,dict(collection,reference="other"))).status_code,409)
        reverse = {"reason":"recorded against wrong invoice","expected_version":1}
        self.assertEqual((await self.send("POST",path+"/"+parent+"/reverse",reverse)).status_code,409)
        self.assertEqual((await self.send("POST",path+"/"+collected.json()["id"]+"/reverse",reverse)).status_code,201)
        self.assertEqual((await self.send("POST",path+"/"+parent+"/reverse",reverse)).status_code,201)
        self.assertEqual((await self.send("POST",path+"/"+parent+"/reverse",reverse)).status_code,409)
        self.assertEqual((await self.summary())["by_currency"][0]["cash_collected"],"0.00")
        external = {"kind":"reference","ledger_owner":"external_erp","reference":"ERP-1",
                    "occurred_at":invoice["occurred_at"]}
        self.assertEqual((await self.send("POST",path,dict(external,amount="100.00"))).status_code,422)
        self.assertEqual((await self.send("POST",path,external)).status_code,201)
        self.assertEqual((await self.send("POST",path,invoice,token=legacy.VIEWER)).status_code,403)

    async def test_malformed_ack_stays_pending_and_invalid_origins_never_receive_events(self):
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.routing import Route
        received = []
        async def untrusted(request):
            received.append(request.url.path)
            return JSONResponse({"receipt":"wrong","event_id":"wrong","replay":False,"payload_hash":"wrong"})
        sink = Starlette(routes=[Route("/{path:path}",untrusted,methods=["POST"])])
        app = supply_app(self.root/"origin-source.sqlite",self.access,legacy.HerdDouble(self.access))
        async with httpx.AsyncClient(base_url="http://supply.test",transport=httpx.ASGITransport(app=app)) as client:
            await self.send("POST",legacy.BASE+"/feed-lots",legacy.OperationsTests.lot_body(self),client=client)
            path = legacy.BASE+"/outbox"
            event = (await self.send("GET",path,client=client)).json()["items"][0]["envelope"]["event_id"]
            with serve(sink) as origin:
                for target in [origin+"/preexisting",origin+"?secret=1",origin+"#fragment",
                               origin.replace("//","//user:password@")]:
                    with self.subTest(target=target),patch.dict(os.environ,{"LIVESTOCK_ECONOMICS_URL":target}):
                        r = await self.send("POST",path+"/dispatch",{"event_id":event},client=client)
                        self.assertEqual(r.status_code,503)
                        self.assertFalse(received,"Delivery transmitted to a malformed configured origin")
                with patch.dict(os.environ,{"LIVESTOCK_ECONOMICS_URL":origin}):
                    self.assertEqual((await self.send("POST",path+"/dispatch",{"event_id":event},client=client)).status_code,503)
            self.assertEqual(received,["/internal/v1/events"])
            self.assertIsNone((await self.send("GET",path,client=client)).json()["items"][0]["acknowledged_at"])

    async def test_source_gaps_and_mixed_valid_measurement_kinds_stay_separate(self):
        for index,(species,currency,amount) in enumerate([("sheep","SAR","10.00"),("goat","USD","2.50"),
                                                         ("cattle","YER","25.25")]):
            e = self.event(source_sequence=2*index+1)
            e["payload"]["receipt"].update(currency=currency,total_cost=amount)
            self.assertEqual((await self.post_event(e)).status_code,200)
            record = {"id":"resource-a","farm_id":legacy.FARM,"species":species,"activity":"dairy","consumed_kg":"2.2",
                      "consumed_dm_kg":None}
            feed = self.event(source_sequence=2*index+2,event_type="feeding.recorded",payload={"record":record})
            self.assertEqual((await self.post_event(feed)).status_code,200)
        with patch.dict(os.environ,{"LIVESTOCK_CORE_EVENT_KEY_FILE":os.environ["LIVESTOCK_SUPPLY_EVENT_KEY_FILE"]}):
            for sequence,(level,unit,disposition,quantity) in enumerate(
                [("tank","L","produced","8"),("individual","kg","excluded","2"),
                 ("individual","L","calf_internal","3")],1):
                e = self.event(producer="livestock-core",source_sequence=sequence,event_type="milk.observed",
                               payload={"resource_id":"resource-a","species":"cattle","activity":"milk","level":level,
                                        "unit":unit,"disposition":disposition,"quantity":quantity,
                                        "measurement_status":"unknown_calibration"})
                self.assertEqual((await self.post_event(e,producer="livestock-core")).status_code,200)
        missing = self.event(source_sequence=8,event_type="ration.version_recorded",payload={"record":{"id":"resource-a","farm_id":legacy.FARM}})
        self.assertEqual((await self.post_event(missing)).status_code,200)
        report = await self.summary()
        self.assertEqual(report["coverage"]["supply-service"]["missing_sequences"],1)
        self.assertEqual([(x["currency"],x["acquisition_cost"],x["sales"]) for x in report["by_currency"]],
                         [("SAR","10.00","0.00"),("USD","2.50","0.00"),("YER","25.25","0.00")])
        self.assertEqual([(r["species"],r["consumed_kg"],r["consumed_dm_kg"]) for r in report["by_species_activity"]],
                         [("cattle","2.2",None),("goat","2.2",None),("sheep","2.2",None)])
        self.assertEqual({(r["level"],r["unit"],r["disposition"],r["reported_quantity"]) for r in report["milk_observations"]},
                         {("tank","L","produced","8"),("individual","kg","excluded","2"),("individual","L","calf_internal","3")})

    async def test_projection_of_issue_partial_return_void_and_acquisition(self):
        app = supply_app(self.root/"valued.sqlite",self.access,legacy.HerdDouble(self.access),clock=lambda:legacy.NOW)
        async with httpx.AsyncClient(base_url="http://supply.test",transport=httpx.ASGITransport(app=app)) as client:
            response = await self.send("POST",legacy.BASE+"/feed-lots",legacy.OperationsTests.lot_body(self,quantity="3",total_cost="1"),client=client)
            lot = response.json()
            issue_body = legacy.OperationsTests.issue_body(self,lot,quantity="2")
            issue = (await self.send("POST",legacy.BASE+"/feed-issues",issue_body,client=client)).json()
            movement = {"kind":"return","issue_id":issue["id"],"quantity":"1","unit":"kg","expected_version":2,
                        "reason":"sealed","occurred_at":"2026-01-03T08:00:00Z"}
            r = await self.send("POST",legacy.BASE+f'/feed-lots/{lot["id"]}/movements',movement,client=client)
            self.assertEqual(r.status_code,201,r.text)
            r = await self.send("POST",legacy.BASE+f'/feed-issues/{issue["id"]}/void',
                                {"expected_version":2,"reason":"correction"},client=client)
            self.assertEqual(r.status_code,200,r.text)
            events = (await self.send("GET",legacy.BASE+"/outbox",client=client)).json()["items"]
            for item,expected_expense in zip(events,["0.00","0.67","0.33","0.00"],strict=True):
                r = await self.post_event(item["envelope"])
                self.assertEqual(r.status_code,200,r.text)
                row = (await self.summary())["by_currency"][0]
                self.assertEqual((row["acquisition_cost"],row["feed_expense"]),("1.00",expected_expense))

    async def test_allocation_conserves_minor_units_binds_policy_and_excludes_purchase(self):
        acquisition=self.event()
        self.assertEqual((await self.post_event(acquisition)).status_code,200)
        issue=self.event(source_sequence=2,event_type="feed_issue.recorded",payload={"issue":{
            "id":"resource-a","farm_id":legacy.FARM,"animal_id":"animal-a","occurred_at":"2025-01-01T00:00:00Z",
            "currency":"USD","cost":"0.05"}})
        self.assertEqual((await self.post_event(issue)).status_code,200)
        period={"name":"Recorded head days","period_start":"2024-12-01T00:00:00Z","period_end":"2025-02-01T00:00:00Z",
                "basis":"head_days","source":"observations-5","centers":[{"center_id":"A","weight":"1","source":"day sheet A"},
                {"center_id":"B","weight":"1","source":"day sheet B"},{"center_id":"C","weight":"1","source":"day sheet C"}]}
        policy=await self.send("POST",legacy.BASE+"/allocation-policies",period)
        self.assertEqual(policy.status_code,201,policy.text)
        self.assertEqual(policy.json().get("farm_id"),legacy.FARM)
        pid=policy.json()["id"]
        allocated={"policy_id":pid,"policy_version":1,"source_event_ids":[acquisition["event_id"]]}
        path=legacy.BASE+"/cost-allocations"
        self.assertEqual((await self.send("POST",path,allocated)).status_code,422)
        allocated["source_event_ids"]=[issue["event_id"]]
        result=await self.send("POST",path,allocated,key="allocate-once")
        self.assertEqual(result.status_code,201,result.text)
        self.assertEqual(result.json()["sources"][0]["by_center"],{"A":"0.02","B":"0.02","C":"0.01"})
        self.assertEqual((await self.send("POST",path,allocated,key="allocate-once")).json(),result.json())
        self.assertEqual((await self.send("POST",path,allocated)).status_code,409)
        edit=dict(period,expected_version=1,centers=[{"center_id":"A","weight":None,"source":"not counted"}])
        self.assertEqual((await self.send("POST",legacy.BASE+f"/allocation-policies/{pid}/versions",edit)).status_code,201)
        self.assertEqual((await self.send("GET",path)).json()["items"][0]["policy_version"],1)
        self.assertIsNone((await self.summary())["operating_margin"]["value"])
        void=self.event(source_sequence=3,event_type="feed_issue.voided",payload={"currency":"USD","restored_cost":"0.05",
                        "issue":{"id":"resource-a","farm_id":legacy.FARM,"animal_id":"animal-a",
                        "occurred_at":"2025-01-01T00:00:00Z","currency":"USD","cost":"0.05"}})
        self.assertEqual((await self.post_event(void)).status_code,200)
        item=(await self.send("GET",path)).json()["items"][0]
        self.assertEqual(item["status"],"requires_review")
        self.assertEqual((await self.send("GET",path,token=legacy.OTHER_TENANT)).json()["items"],[])

    async def test_later_stock_offsets_restate_original_issue_and_loss_period_only(self):
        def movement(sequence, identifier, direction, amount, occurred, **links):
            return self.event(source_sequence=sequence,resource_id=identifier,event_type="stock.movement_recorded",
                              occurred_at=occurred,payload={"record":{"id":identifier,"farm_id":legacy.FARM,"stock_direction":direction,
                              "cost":amount,"currency":"USD",**links}})
        first, later = "2025-01-03T08:00:00Z", "2025-01-10T08:00:00Z"
        issue = self.event(event_type="feed_issue.recorded",resource_id="issue",occurred_at=first,
                           payload={"issue":{"id":"issue","farm_id":legacy.FARM,"animal_id":"animal-a",
                                    "occurred_at":first,"cost":"0.05","currency":"USD"}})
        loss = movement(2,"loss","decrease","0.10",first)
        returned = movement(3,"return","increase","0.02",later,issue_id="issue")
        corrected = movement(4,"correction","increase","0.06",later,movement_id="loss")
        async def expenses(start,end):
            response = await self.client.get(legacy.BASE+"/reports/period",
                params={"from_at":start,"until_at":end,"revenue_basis":"sale"},
                headers={"Authorization":"Bearer "+legacy.OWNER})
            self.assertEqual(response.status_code,200,response.text)
            return response.json()["by_currency"]
        # Receive the offsets before their origins, like a recovering relay.
        for item in (returned,corrected):
            self.assertEqual((await self.post_event(item)).status_code,200)
        for item in (issue,loss):
            self.assertEqual((await self.post_event(item)).status_code,200)
        rows = await expenses(first,later)
        self.assertEqual(rows[0]["confirmed_direct_expense"],"0.07")
        self.assertEqual(await expenses(later,"2025-01-11T00:00:00Z"),[])

    async def test_period_contribution_separates_recorded_sales_from_costs_and_collections(self):
        supply=self.event()
        self.assertEqual((await self.post_event(supply)).status_code,200)
        issue=self.event(source_sequence=2,event_type="feed_issue.recorded",payload={"issue":{
            "id":"resource-a","farm_id":legacy.FARM,"animal_id":"animal-a","occurred_at":"2025-01-01T00:00:00Z",
            "currency":"USD","cost":"3.25"}})
        self.assertEqual((await self.post_event(issue)).status_code,200)
        for kind,amount in [("sale","9.00"),("invoice","12")]:
            r=await self.send("POST",legacy.BASE+"/financial-records",{"kind":kind,"currency":"USD","amount":amount,
                              "reference":kind+"-1","ledger_owner":"local_operational","occurred_at":"2025-01-03T00:00:00Z"})
            self.assertEqual(r.status_code,201,r.text)
        params={"from_at":"2025-01-01T00:00:00Z","until_at":"2025-02-01T00:00:00Z","revenue_basis":"sale"}
        headers={"Authorization":"Bearer "+legacy.OWNER}
        r=await self.client.get(legacy.BASE+"/reports/period",params=params,headers=headers)
        self.assertEqual(r.status_code,200,r.text)
        row=r.json()["by_currency"][0]
        self.assertEqual((row["recorded_revenue"],row["confirmed_direct_expense"],row["documented_contribution"]),("9.00","3.25","5.75"))
        self.assertIsNone(r.json()["net_profit"])
        params["revenue_basis"]="invoice"
        row=(await self.client.get(legacy.BASE+"/reports/period",params=params,headers=headers)).json()["by_currency"][0]
        self.assertEqual(row["documented_contribution"],"8.75")

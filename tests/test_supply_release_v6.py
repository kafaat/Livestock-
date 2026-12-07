"""Location stock chronology and public/private medication evidence boundaries."""
from contextlib import closing
import json
import sqlite3
from pathlib import Path

import httpx
import unittest
from uuid import uuid4

from common.auth import Principal
from common.outbox import append_event
from tests import test_operations as legacy


EARLY = "2026-01-03T08:00:00Z"
LATE = "2026-01-10T08:00:00Z"


class SupplyReleaseTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = legacy.OperationsTests.asyncSetUp
    asyncTearDown = legacy.OperationsTests.asyncTearDown
    make_client = legacy.OperationsTests.make_client
    send = legacy.OperationsTests.send

    async def test_real_core_feeding_uses_group_at_occurrence_after_later_membership(self):
        from common.clients import HerdClient
        from services.herd.app import create_app as herd_app
        from services.operations.app import create_app as supply_app
        root = Path(self.temporary.name)
        core = herd_app(root/"group-core.sqlite",self.access,clock=lambda:self.now)
        source = HerdClient("http://core",transport=httpx.ASGITransport(app=core))
        supply = supply_app(root/"group-supply.sqlite",self.access,source,clock=lambda:self.now)
        async with self.make_client(core) as animals,self.make_client(supply) as operations:
            async def submit(client,path,body):
                response = await self.send("POST",legacy.BASE+"/"+path,body,client=client)
                self.assertEqual(response.status_code,201,response.text)
                return response.json()
            group = await submit(animals,"groups",{"name":"cohort","species":"goat","counted_headcount":1,
                                 "effective_at":"2026-01-01T00:00:00Z"})
            animal = await submit(animals,"animals",{"species":"goat","sex":"female","breed":None,
                                  "birth":{"mode":"known","date":"2026-01-08"},"dam_id":None,"sire_id":None})
            await submit(animals,f"groups/{group['id']}/moves",{"animal_id":animal["id"],"expected_animal_version":1,
                         "from_group_id":None,"expected_source_version":None,"expected_version":1,"effective_at":LATE})
            ration = await submit(operations,"rations",{"name":"recorded","species":"goat","activity":"dairy",
                                  "state":"approved","source":"sheet","components":[{"name":"hay","quantity":"1","unit":"kg"}]})
            feed = {"ration_id":ration["id"],"group_id":group["id"],"ration_version":1,"activity":"dairy","unit":"kg",
                    "provided":"2","leftover":"0","waste":"0"}
            for when,count,per_head in ((EARLY,1,"2"),(LATE,2,"1")):
                recorded = await submit(operations,"feedings",dict(feed,occurred_at=when))
                self.assertEqual(recorded["group_snapshot"]["total_headcount"],count)
                self.assertEqual(recorded["consumed_per_head_kg"],per_head)

    async def lot(self, kind):
        response = await self.send("POST", legacy.BASE+"/material-lots", {
            "kind":kind,"product":"sample","batch_ref":"B","supplier_ref":"delivery","source":"book",
            "location":"A","received_at":"2026-01-01T00:00:00Z","quantity":"10","unit":"unit",
            "total_cost":"1.01","currency":"SAR",
        })
        self.assertEqual(response.status_code,201,response.text)
        return response.json()["id"]

    async def movement(self, lot, kind, when, version, location, quantity, destination=None):
        return await self.send("POST",legacy.BASE+f"/material-lots/{lot}/movements",{
            "kind":kind,"from_location":location,"to_location":destination,"quantity":quantity,
            "unit":"unit","expected_version":version,"occurred_at":when,"reason":"stock evidence",
        })

    async def test_historical_material_uses_stock_at_affected_location_and_preserves_later_postings(self):
        lot = await self.lot("material")
        self.assertEqual((await self.movement(lot,"transfer",LATE,1,"A","5","B")).status_code,201)
        invalid = await self.movement(lot,"issue",EARLY,2,"B","1")
        self.assertEqual(invalid.status_code,409,invalid.text)
        # A backdated charge of half would reprice the already booked five-unit
        # transfer by one cent after integer residual allocation.
        invalid = await self.movement(lot,"issue",EARLY,2,"A","5")
        self.assertEqual(invalid.status_code,409,invalid.text)
        # Earlier charge of one leaves the immutable later transfer value intact.
        valid = await self.movement(lot,"issue",EARLY,2,"A","1")
        self.assertEqual(valid.status_code,201,valid.text)
        self.assertEqual(valid.json()["cost"],"0.10")
        saved = (await self.send("GET",legacy.BASE+"/material-lots")).json()["items"][0]
        self.assertEqual((saved["remaining_quantity"],saved["remaining_cost"],saved["version"]),("9","0.91",3))

    async def test_reconciled_issue_respects_location_history_and_minimizes_public_events(self):
        lot = await self.lot("medication")
        self.assertEqual((await self.movement(lot,"transfer",LATE,1,"A","3","B")).status_code,201)
        administration = str(uuid4())
        secret = "private-clinical-reason-" + str(uuid4())
        link = {"lot_id":lot,"administration_id":administration,"from_location":"B","reason":secret}
        path = legacy.BASE + "/material-reconciliations"
        pending = (await self.send("POST",path,link)).json()
        source = {"id":administration,"farm_id":legacy.FARM,"version":1,"kind":"vaccination","product":"sample",
                  "product_lot_ref":lot,"quantity":"3","unit":"unit","occurred_at":EARLY}
        async def record(token, farm, identifier):
            return source
        self.herd.get_health_record = record
        resolve = path + f"/{pending['id']}/resolve"
        rejected = await self.send("POST",resolve,{"expected_version":2})
        self.assertEqual(rejected.status_code,409,rejected.text)
        self.assertEqual((await self.send("GET",path)).json()["items"][0]["status"],"pending")
        source["occurred_at"] = LATE
        accepted = await self.send("POST",resolve,{"expected_version":2})
        self.assertEqual(accepted.status_code,201,accepted.text)
        self.assertEqual(accepted.json()["administration_id"],administration)
        self.assertEqual((await self.send("GET",path)).json()["items"][0]["reason"],secret)
        for public in (legacy.BASE+"/outbox", legacy.BASE+f"/material-lots/{lot}/movements"):
            read = await self.send("GET",public,token=legacy.VIEWER)
            self.assertEqual(read.status_code,200)
            self.assertNotIn(secret,read.text)
            self.assertNotIn(administration,read.text)
        with closing(sqlite3.connect(self.db_path)) as db:
            events = [json.loads(row[0]) for row in db.execute("SELECT envelope_json FROM domain_outbox")]
        for event in events:
            self.assertNotIn(secret,json.dumps(event))
            self.assertNotIn(administration,json.dumps(event))
        cost = events[-1]["payload"]["record"]
        self.assertEqual((cost["cost"],cost["currency"],cost["kind"]),("0.30","SAR","issue"))

    async def test_older_immutable_outbox_events_remain_private_in_list_and_dispatch_receipt(self):
        sensitive = "legacy-private-text-" + str(uuid4())
        record = {"id":str(uuid4()),"farm_id":legacy.FARM,"version":1,"reason":sensitive,
                  "from_location":"A","administration_id":str(uuid4())}
        principal = Principal("owner-a","tenant-a",legacy.FARM,"owner")
        with closing(sqlite3.connect(self.db_path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                event = append_event(db,principal,producer="supply-service",event_type="material.reconciliation_requested",
                                     resource_id=record["id"],aggregate_version=1,operation_id=str(uuid4()),
                                     payload={"record":record,"input":record},occurred_at=EARLY,recorded_at=EARLY)
                db.execute("UPDATE domain_delivery SET acknowledged_at=?,receipt=? WHERE event_id=?",
                           (LATE,"signed-confirmation",event["event_id"]))
        listed = (await self.send("GET",legacy.BASE+"/outbox",token=legacy.VIEWER)).json()["items"][0]
        dispatched = (await self.send("POST",legacy.BASE+"/outbox/dispatch",{"event_id":event["event_id"]})).json()
        for result in (listed,dispatched):
            self.assertEqual(result["receipt"],"signed-confirmation")
            self.assertEqual(result["envelope"]["event_id"],event["event_id"])
            self.assertNotIn(sensitive,json.dumps(result))
            self.assertNotIn(record["administration_id"],json.dumps(result))
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertIn(sensitive,db.execute("SELECT envelope_json FROM domain_outbox").fetchone()[0])

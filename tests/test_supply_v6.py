"""Supply ration provenance, consumption evidence, movements and migration."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest

from tests import test_operations as legacy
from services.operations import app as operations

BASE = legacy.BASE
WHEN = "2026-01-03T08:00:00Z"


class SupplyTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = legacy.OperationsTests.asyncSetUp
    asyncTearDown = legacy.OperationsTests.asyncTearDown
    make_client = legacy.OperationsTests.make_client
    send = legacy.OperationsTests.send
    lot = legacy.OperationsTests.lot
    lot_body = legacy.OperationsTests.lot_body
    issue = legacy.OperationsTests.issue
    issue_body = legacy.OperationsTests.issue_body

    def ration(self,species):
        return {"name":"Morning mix","species":species,"activity":"dairy","state":"approved",
                "source":"trial sheet 6","components":[{"name":"hay","quantity":"10","unit":"kg"}]}

    async def test_ration_history_scope_and_explicit_measurements(self):
        for species in ["sheep","goat","cattle"]:
            self.herd.animals[("tenant-a",legacy.FARM,legacy.ANIMAL)]["species"] = species
            ration = self.ration(species)
            r = await self.send("POST",BASE+"/rations",ration)
            self.assertEqual(r.status_code,201,r.text)
            self.assertEqual(r.json().get("farm_id"),legacy.FARM)
            identifier = r.json()["id"]
            self.assertEqual(r.json()["approved_by"],"owner-a")
            feed = {"ration_id":identifier,"ration_version":1,"animal_id":legacy.ANIMAL,
                    "occurred_at":WHEN,"activity":"dairy","unit":"kg","planned":"3","provided":"2"}
            first = await self.send("POST",BASE+"/feedings",feed,key="feed-"+identifier)
            self.assertEqual(first.status_code,201,first.text)
            self.assertIsNone(first.json()["consumed_kg"])
            self.assertIsNone(first.json()["consumed_dm_kg"])
            updated = await self.send("POST",BASE+f"/rations/{identifier}/versions",
                                      dict(ration,source="sheet 7",expected_version=1,state="draft"))
            self.assertEqual(updated.status_code,201,updated.text)
            self.assertEqual(updated.json()["version"],2)
            self.assertEqual((await self.send("POST",BASE+"/feedings",dict(feed,ration_version=2))).status_code,422)
            observed = await self.send("POST",BASE+"/feedings",dict(feed,leftover="0.5",waste="0.1"))
            self.assertEqual(observed.json()["consumed_kg"],"1.4")
            self.assertIsNone(observed.json()["consumed_dm_kg"])
            self.assertEqual(observed.json()["ration_version"],1)
            other = "cattle" if species=="goat" else "goat"
            self.herd.animals[("tenant-a",legacy.FARM,legacy.ANIMAL)]["species"] = other
            self.assertEqual((await self.send("POST",BASE+"/feedings",feed)).status_code,422)
            self.assertEqual((await self.send("POST",BASE+"/feedings",feed,key="feed-"+identifier)).json(),first.json())
            self.assertEqual((await self.send("POST",BASE+"/feedings",feed,token=legacy.OTHER_TENANT)).status_code,404)

    async def test_group_source_and_as_of_control_denominator(self):
        from uuid import uuid4
        group = str(uuid4())
        snapshots = {"group_id":group,"species":"goat","as_of":WHEN,"observed_at":WHEN,"source":"livestock-core",
                     "version":3,"complete":False,"total_headcount":4,"identified_headcount":2,"counted_headcount":2,
                     "animal_ids":[]}
        async def snapshot(token,farm,group_id,as_of):
            return dict(snapshots)
        self.herd.get_group_snapshot = snapshot
        r = await self.send("POST",BASE+"/rations",self.ration("goat"))
        self.assertEqual(r.status_code,201,r.text)
        feed = {"ration_id":r.json()["id"],"ration_version":1,"group_id":group,"occurred_at":WHEN,
                "activity":"dairy","unit":"g","provided":"2000","leftover":"100","waste":"300"}
        result = await self.send("POST",BASE+"/feedings",feed)
        self.assertEqual(result.status_code,201,result.text)
        self.assertIsNone(result.json()["consumed_per_head_kg"])
        self.assertEqual(result.json()["group_snapshot"]["version"],3)
        snapshots["complete"] = True
        snapshots["animal_ids"] = [str(uuid4()),str(uuid4())]
        result = await self.send("POST",BASE+"/feedings",feed)
        self.assertEqual(result.json()["consumed_per_head_kg"],"0.4")
        snapshots["as_of"] = "2024-01-01T00:00:00Z"
        self.assertEqual((await self.send("POST",BASE+"/feedings",feed)).status_code,503)

    async def test_partial_return_remainder_only_void_and_waste_valuation(self):
        lot = await self.lot(quantity="3",total_cost="1.00")
        issue = await self.issue(lot,quantity="2")
        path = BASE+"/feed-lots/"+lot["id"]+"/movements"
        movement = {"kind":"return","issue_id":issue["id"],"quantity":"1","unit":"kg","expected_version":2,
                    "reason":"sealed feed returned","occurred_at":WHEN}
        ret = await self.send("POST",path,movement,key="return-stable")
        self.assertEqual(ret.status_code,201,ret.text)
        self.assertEqual(ret.json()["cost"],"0.34")
        self.assertEqual((await self.send("POST",path,movement,key="return-stable")).json(),ret.json())
        self.assertEqual((await self.send("POST",path,dict(movement,quantity="2",expected_version=3))).status_code,409)
        r = await self.send("POST",BASE+f'/feed-issues/{issue["id"]}/void',{"expected_version":2,"reason":"correction"})
        self.assertEqual(r.status_code,200,r.text)
        balance = (await self.send("GET",BASE+"/feed-lots")).json()["items"][0]
        self.assertEqual((balance["remaining_quantity_kg"],balance["remaining_cost"]),("3","1.00"))
        movement = {"kind":"waste","quantity":"1","unit":"kg","expected_version":4,"reason":"spillage","occurred_at":WHEN}
        self.assertEqual((await self.send("POST",path,movement)).status_code,201)
        movement.update(kind="adjustment",direction="decrease",expected_version=5,quantity="3")
        self.assertEqual((await self.send("POST",path,movement)).status_code,409)
        report = (await self.send("GET",BASE+"/cost-summary")).json()["by_currency"][0]
        self.assertEqual(report,{"currency":"USD","acquisition_cost":"1.00","feed_expense":"0.33"})

    async def test_legacy_backfill_has_no_phantom_stock_or_duplicate_facts(self):
        lot = await self.lot()
        await self.issue(lot)
        old = Path(self.temporary.name)/"old.sqlite"
        with closing(sqlite3.connect(old)) as con:
            con.row_factory = sqlite3.Row
            con.executescript(operations.LEGACY_SCHEMA)
            con.execute("ATTACH DATABASE ? AS existing",(str(self.db_path),))
            for table in ["feed_lots","feed_issues","audit_events","outbox","idempotency"]:
                con.execute(f"INSERT INTO {table} SELECT * FROM existing.{table}")
            con.commit()
            con.executescript(operations.SCHEMA)
            con.execute("BEGIN")
            self.assertEqual(operations.backfill_legacy(con),2)
            con.commit()
            ids = [r[0] for r in con.execute("SELECT event_id FROM domain_outbox ORDER BY event_id")]
            with closing(sqlite3.connect(self.db_path)) as current:
                self.assertEqual(ids,[r[0] for r in current.execute("SELECT event_id FROM domain_outbox ORDER BY event_id")])
            self.assertEqual(operations.backfill_legacy(con),0)
            self.assertEqual(con.execute("SELECT remaining_quantity_mg FROM feed_lots").fetchone()[0],8000000)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM outbox").fetchone()[0],2)

    async def test_unmigrated_database_requires_explicit_atomic_upgrade(self):
        old = Path(self.temporary.name)/"legacy-restart.sqlite"
        with closing(sqlite3.connect(old)) as con:
            con.executescript(operations.LEGACY_SCHEMA)
        with self.assertRaisesRegex(ValueError,"migration"):
            operations.create_app(old,self.access,self.herd)
        with closing(sqlite3.connect(old)) as con:
            self.assertFalse(con.execute("SELECT 1 FROM sqlite_master WHERE name='domain_outbox'").fetchone())
        operations.migrate_v5(old)
        operations.migrate_v5(old)
        migrated = operations.create_app(old,self.access,self.herd)
        async with self.make_client(migrated) as client:
            self.assertEqual((await client.get("/health/ready")).status_code,200)

    async def test_group_assignment_validity_and_supplied_dry_matter_analysis_survive_versioning(self):
        from uuid import uuid4
        group = str(uuid4())
        async def group_snapshot(token,farm,identifier,as_of):
            if identifier != group:
                from common.api import DomainError
                raise DomainError(404,"GROUP_NOT_FOUND","No such group in the current farm")
            return {"group_id":group,"species":"cattle","as_of":as_of,"observed_at":"2026-01-01T00:00:00Z",
                    "source":"livestock-core","version":1,"complete":True,"total_headcount":2,
                    "counted_headcount":2,"identified_headcount":0,"animal_ids":[]}
        self.herd.get_group_snapshot = group_snapshot
        recipe = dict(self.ration("cattle"),assigned_group_id=group,target="for January recorded barn ration",
                      valid_from="2026-01-02T00:00:00Z",valid_until="2026-01-05T00:00:00Z",
                      analysis={"source":"lab-72","dry_matter_percent":"40.0"},
                      price={"amount":"50","currency":"SAR","per_quantity":"1","unit":"kg","source":"supplier quote 5"})
        r = await self.send("POST",BASE+"/rations",recipe)
        self.assertEqual(r.status_code,201,r.text)
        self.assertEqual(r.json()["assignment_snapshot"]["source"],"livestock-core")
        feed = {"ration_id":r.json()["id"],"ration_version":1,"group_id":group,"occurred_at":WHEN,
                "activity":"dairy","unit":"kg","provided":"3","leftover":"0.4","waste":"0.1"}
        result = await self.send("POST",BASE+"/feedings",feed)
        self.assertEqual(result.status_code,201,result.text)
        self.assertEqual(result.json()["consumed_dm_kg"],"1")
        self.assertEqual((await self.send("POST",BASE+"/feedings",dict(feed,occurred_at="2026-01-05T00:00:00Z"))).status_code,422)
        self.assertEqual((await self.send("POST",BASE+"/rations",dict(recipe,assigned_group_id=str(uuid4())))).status_code,404)
        self.assertEqual((await self.send("POST",BASE+"/rations",dict(recipe,policy="lowest_cost_auto"))).status_code,422)
        self.assertEqual((await self.send("POST",BASE+"/rations",recipe,token=legacy.COLLEAGUE)).status_code,403)

    async def test_stock_transfer_medication_reconciliation_and_threshold(self):
        lots=BASE+"/material-lots"
        entry={"kind":"medication","product":"Recorded product","batch_ref":"B-04","supplier_ref":"delivery-8",
               "source":"signed receipt","received_at":"2026-01-01T00:00:00Z","quantity":"10","unit":"mL",
               "location":"A","total_cost":"1.01","currency":"SAR","reorder_at":"7"}
        r=await self.send("POST",lots,entry)
        self.assertEqual(r.status_code,201,r.text)
        lot=r.json()["id"]
        move={"kind":"transfer","from_location":"A","to_location":"B","quantity":"3","unit":"mL",
              "expected_version":1,"occurred_at":WHEN,"reason":"ward delivery"}
        path=lots+"/"+lot+"/movements"
        self.assertEqual((await self.send("POST",path,move)).status_code,201)
        move.update(quantity="8",expected_version=2)
        self.assertEqual((await self.send("POST",path,move)).status_code,409)
        stock=(await self.send("GET",lots)).json()["items"][0]
        self.assertEqual((stock["remaining_quantity"],stock["remaining_cost"],stock["reorder_status"]),("10","1.01","above"))
        import uuid
        administration=str(uuid.uuid4())
        link={"lot_id":lot,"administration_id":administration,"from_location":"B","reason":"actual recorded administration"}
        pending=await self.send("POST",BASE+"/material-reconciliations",link)
        self.assertEqual(pending.status_code,201,pending.text)
        resolve=BASE+"/material-reconciliations/"+pending.json()["id"]+"/resolve"
        record={"id":administration,"farm_id":legacy.FARM,"animal_id":legacy.ANIMAL,"version":1,"kind":"treatment_plan",
                "product":entry["product"],"product_lot_ref":lot,"quantity":"3","unit":"mL","occurred_at":WHEN}
        async def clinical(token,farm,ident):
            return dict(record)
        self.herd.get_health_record=clinical
        self.assertEqual((await self.send("POST",resolve,{"expected_version":2})).status_code,422)
        self.assertEqual((await self.send("GET",BASE+"/material-reconciliations")).json()["items"][0]["status"],"pending")
        record["kind"]="administration"
        record["quantity"]="4"
        self.assertEqual((await self.send("POST",resolve,{"expected_version":2})).status_code,409)
        record["quantity"]="3"
        done=await self.send("POST",resolve,{"expected_version":2},key="resolve-clinical")
        self.assertEqual(done.status_code,201,done.text)
        self.assertEqual(done.json()["cost"],"0.30")
        self.assertEqual((await self.send("POST",resolve,{"expected_version":2},key="resolve-clinical")).json(),done.json())
        self.assertEqual((await self.send("POST",resolve,{"expected_version":3})).status_code,409)
        stock=(await self.send("GET",lots)).json()["items"][0]
        self.assertEqual((stock["remaining_quantity"],stock["remaining_cost"],stock["reorder_status"]),("7","0.71","at_or_below"))
        self.assertEqual((await self.send("GET",lots,token=legacy.OTHER_TENANT)).json()["items"],[])

    async def test_pending_material_request_can_be_corrected_without_erasing_history(self):
        from uuid import uuid4
        lot=(await self.send("POST",BASE+"/material-lots",{"kind":"medication","product":"field product",
            "batch_ref":"B-04","supplier_ref":"delivery-8","source":"signed receipt","received_at":"2026-01-01T00:00:00Z",
            "quantity":"2","unit":"mL","location":"A","total_cost":"1.00","currency":"SAR"})).json()["id"]
        payload={"lot_id":lot,"administration_id":str(uuid4()),"from_location":"wrong","reason":"initial request"}
        pending=(await self.send("POST",BASE+"/material-reconciliations",payload)).json()
        correction=dict(payload,from_location="A",reason="wrong store selected",expected_version=1)
        path=BASE+"/material-reconciliations/"+pending["id"]+"/corrections"
        r=await self.send("POST",path,correction)
        self.assertEqual(r.status_code,201,r.text)
        self.assertEqual((r.json()["previous_version"],r.json()["version"],r.json()["status"]),(1,2,"pending"))
        self.assertEqual((await self.send("POST",path,correction)).status_code,409)
        events=(await self.send("GET",BASE+"/outbox")).json()["items"]
        self.assertEqual([x["envelope"]["payload"]["record"]["from_location"] for x in events
                          if x["envelope"]["resource_id"]==pending["id"]],["wrong","A"])

    async def test_approval_replay_requires_current_approval_role(self):
        recipe=self.ration("goat")
        r=await self.send("POST",BASE+"/rations",recipe,key="approved-one")
        self.assertEqual(r.status_code,201,r.text)
        tenant,actor,_,farms=self.access.identities[legacy.OWNER]
        self.access.identities[legacy.OWNER]=(tenant,actor,"storekeeper",farms)
        replay=await self.send("POST",BASE+"/rations",recipe,key="approved-one")
        self.assertEqual(replay.status_code,403)

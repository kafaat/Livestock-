"""Production economics through actual Access, Core, Supply and signed receipts.

Amounts below are hand-calculated; no domain or authorization method is mocked.
ASGI is the transport, not evidence of deployment or field measurements.
"""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

from common.auth import AccessClient
from common.clients import HerdClient
from common.db import canonical_json, fingerprint
from common.outbox import signature
from services.access.app import create_app as access_app, provision
from services.herd.app import create_app as core_app
from services.operations.app import create_app as supply_app
from services.economics.app import create_app as economics_app


START = "2026-12-01T08:00:00Z"
MID = "2026-12-02T08:00:00Z"
END = "2026-12-03T08:00:00Z"
NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
PASSWORD = "synthetic-production-test-password"


class ProductionEconomicsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().slow_callback_duration = 2
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.access_db = self.root / "access.sqlite"
        self.owner = provision(self.access_db, username="owner", password=PASSWORD, display_name="owner")
        self.other = provision(self.access_db, username="other", password=PASSWORD, display_name="other")
        self.farm = self.owner["farm_id"]
        self.access = access_app(self.access_db, clock=lambda: NOW)
        self.auth_client = self.client(self.access, "access")
        self.token = (await self.auth_client.post("/v1/login", json={"username":"owner", "password":PASSWORD})).json()["access_token"]
        self.other_token = (await self.auth_client.post("/v1/login", json={"username":"other", "password":PASSWORD})).json()["access_token"]
        self.authority = AccessClient("http://access", transport=httpx.ASGITransport(app=self.access))
        self.core = core_app(self.root / "core.sqlite", self.authority, clock=lambda: NOW)
        self.core_http = self.client(self.core, "core")
        self.herd_client = HerdClient("http://core", transport=httpx.ASGITransport(app=self.core))
        self.supply = supply_app(self.root / "supply.sqlite", self.authority, self.herd_client, clock=lambda: NOW)
        self.supply_http = self.client(self.supply, "supply")
        self.economics = economics_app(self.root / "economics.sqlite", self.authority, clock=lambda: NOW)
        self.economics_http = self.client(self.economics, "economics")
        self.key = secrets.token_bytes(40).hex().encode()
        keyfile = self.root / "supply.key"
        keyfile.write_bytes(self.key)
        keyfile.chmod(0o600)
        self.enterContext(patch.dict(os.environ, {"LIVESTOCK_SUPPLY_EVENT_KEY_FILE": str(keyfile)}))

    def client(self, app, name):
        client = httpx.AsyncClient(base_url="http://" + name, transport=httpx.ASGITransport(app=app))
        self.addAsyncCleanup(client.aclose)
        return client

    async def req(self, client, path, body=None, *, status=None, key=None, token=None, farm=None, params=None):
        headers = {"Authorization":"Bearer " + (token or self.token), "Idempotency-Key":key or str(uuid4())}
        response = await client.request("POST" if body is not None else "GET", "/v1/farms/" + (farm or self.farm) + "/" + path,
                                        headers=headers, json=body, params=params)
        self.assertEqual(response.status_code, status or (201 if body is not None else 200), response.text)
        return response.json()

    async def animal(self, species="goat"):
        return await self.req(self.core_http, "animals", {"species":species, "sex":"female", "birth":{"mode":"unknown"},
            "tag":None, "breed":None, "dam_id":None, "sire_id":None})

    async def ration(self, species="goat", activity="fattening", analysis=True):
        return await self.req(self.supply_http, "rations", {"name":"Observed ration", "species":species, "activity":activity,
            "state":"approved", "source":"recorded ration sheet", "components":[{"name":"hay", "quantity":"10", "unit":"kg"}],
            "analysis":{"source":"lab-DM-1", "dry_matter_percent":"80"} if analysis else None})

    async def issue(self, animal, quantity="4", cost="12.00", when=START, currency="SAR"):
        lot = await self.req(self.supply_http, "feed-lots", {"name":"Measured feed lot", "quantity":quantity, "unit":"kg",
            "total_cost":cost, "currency":currency, "received_at":"2026-11-30T00:00:00Z"})
        return await self.req(self.supply_http, "feed-issues", {"animal_id":animal["id"], "lot_id":lot["id"],
            "quantity":quantity, "unit":"kg", "occurred_at":when, "note":None})

    def feeding_body(self, animal, ration, issue, **changes):
        return dict({"animal_id":animal["id"], "ration_id":ration["id"], "ration_version":1, "activity":ration["activity"],
            "unit":"kg", "provided":"4", "leftover":"0.5", "waste":"0.5", "occurred_at":END,
            "interval_start":START, "interval_end":END, "feed_issue_ids":[issue["id"]],
            "source":"weighed provided, leftover and waste for this interval", "measurement_basis":"measured_mass_balance",
            "coverage":"complete_interval"}, **changes)

    async def relay(self, *, skip=()):
        events = (await self.req(self.supply_http, "outbox"))["items"]
        for item in events:
            envelope = item["envelope"]
            if envelope["event_id"] in skip:
                continue
            raw = canonical_json(envelope).encode()
            stamp = str(int(time.time()))
            response = await self.economics_http.post("/internal/v1/events", content=raw, headers={
                "Content-Type":"application/json", "X-Event-Producer":"supply-service", "X-Event-Timestamp":stamp,
                "X-Event-Signature":signature(self.key, stamp, raw)})
            self.assertEqual(response.status_code, 200, response.text)
        return events

    async def test_supply_links_observed_interval_once_and_preserves_receipt(self):
        animal, ration = await self.animal(), await self.ration()
        issue = await self.issue(animal)
        body = self.feeding_body(animal, ration, issue)
        recorded = await self.req(self.supply_http, "feedings", body, key="same-observation")
        self.assertEqual((recorded["consumed_kg"], recorded["consumed_dm_kg"]), ("3", "2.4"))
        self.assertEqual(recorded["consumption_basis"], "measured_mass_balance")
        replay = await self.req(self.supply_http, "feedings", body, key="same-observation", status=200)
        self.assertEqual(replay, recorded)
        duplicate = await self.req(self.supply_http, "feedings", body, status=409)
        self.assertEqual(duplicate["error"]["code"], "ISSUE_ALREADY_LINKED")
        evidence = await self.req(self.supply_http, "production-evidence", params={"from_at":START, "until_at":END, "animal_id":animal["id"]})
        self.assertEqual(evidence["feedings"][0]["id"], recorded["id"])
        self.assertEqual(evidence["feed_issues"][0]["id"], issue["id"])
        self.assertGreater(evidence["last_sequence"], 0)
        self.assertEqual((await self.req(self.supply_http, "feed-lots"))["items"][0]["remaining_quantity_kg"], "0")

    def enable_reports(self):
        try:
            from services.economics.evidence import CoreEvidenceClient, SupplyEvidenceClient
        except ImportError:
            self.fail("Authenticated finite production evidence clients are unavailable")
        self.economics=economics_app(self.root / "economics.sqlite",self.authority,clock=lambda:NOW,
            core_client=CoreEvidenceClient("http://core",transport=httpx.ASGITransport(app=self.core)),
            supply_client=SupplyEvidenceClient("http://supply",transport=httpx.ASGITransport(app=self.supply)))
        self.economics_http=self.client(self.economics,"economics")

    async def weights(self,animal,first="40",last="42",basis="measured"):
        result=[]
        for quantity,when in ((first,START),(last,END)):
            result.append(await self.req(self.core_http,f"animals/{animal['id']}/weights",{
                "quantity":quantity,"unit":"kg","observed_at":when,"method":"same calibrated scale",
                "source":"recorded scale reading","measurement_basis":basis}))
        return result

    def growth_params(self,animal,weights,activity="fattening"):
        return {"animal_id":animal["id"],"first_weight_id":weights[0]["id"],"last_weight_id":weights[1]["id"],"activity":activity}

    async def test_growth_cost_uses_only_linked_expense_and_observed_full_interval(self):
        self.enable_reports()
        animal,ration=await self.animal(),await self.ration()
        weights=await self.weights(animal)
        issue=await self.issue(animal)
        feeding=await self.req(self.supply_http,"feedings",self.feeding_body(animal,ration,issue))
        await self.relay()
        report=await self.req(self.economics_http,"reports/growth-cost",params=self.growth_params(animal,weights))
        self.assertEqual(report["farm_id"],self.farm)
        self.assertEqual(report["status"],"computed")
        self.assertEqual((report["growth"]["gain_kg"],report["feeding"]["consumed_kg"],report["feeding"]["consumed_dm_kg"]),("2","3","2.4"))
        self.assertEqual(report["feeding"]["feed_conversion_dm_kg_per_kg_gain"],"1.2")
        self.assertEqual(report["by_currency"],[{"currency":"SAR","documented_feed_expense":"12.00","cost_per_kg_gain":"6"}])
        self.assertEqual(report["denominator"],{"measurement_level":"individual","animal_count":1,"gain_kg":"2"})
        self.assertEqual(report["provenance"]["feeding_ids"],[feeding["id"]])
        observations=report["provenance"].get("feeding_evidence",[])
        self.assertEqual([item.get("analysis_source") for item in observations],["lab-DM-1"])
        self.assertEqual(report["coverage"]["missing_intervals"],[])
        # Repeated delivery and repeated reads cannot create a second expense.
        await self.relay()
        again=await self.req(self.economics_http,"reports/growth-cost",params=self.growth_params(animal,weights))
        self.assertEqual(again["by_currency"],report["by_currency"])

    async def test_growth_unknown_measures_gaps_estimates_and_zero_never_become_ratios(self):
        self.enable_reports()
        cases=[("missing_dm",{},False,"measured","42","dry_matter_analysis_missing"),
               ("missing_consumption",{"leftover":None,"measurement_basis":"unknown"},True,"measured","42","consumption_not_measured"),
               ("estimated_feed",{"measurement_basis":"estimated"},True,"measured","42","consumption_not_measured"),
               ("gap",{"interval_end":MID},True,"measured","42","feeding_interval_gaps"),
               ("estimated_weight",{},True,"estimated","42","estimated_weights"),
               ("zero_gain",{},True,"measured","40","nonpositive_growth"),
               ("weight_loss",{},True,"measured","39","nonpositive_growth")]
        for name,changes,analysis,basis,last,reason in cases:
            with self.subTest(case=name):
                animal,ration=await self.animal(),await self.ration(analysis=analysis)
                weights=await self.weights(animal,last=last,basis=basis)
                issue=await self.issue(animal)
                await self.req(self.supply_http,"feedings",self.feeding_body(animal,ration,issue,**changes))
                await self.relay()
                report=await self.req(self.economics_http,"reports/growth-cost",params=self.growth_params(animal,weights))
                self.assertEqual(report["status"],"undetermined")
                self.assertIn(reason,report["reasons"])
                self.assertIsNone(report["feeding"]["feed_conversion_dm_kg_per_kg_gain"])
                self.assertTrue(all(row["cost_per_kg_gain"] is None for row in report["by_currency"]))
                if reason=="consumption_not_measured":
                    self.assertIsNone(report["feeding"]["consumed_kg"])
                    self.assertIsNone(report["feeding"]["consumed_dm_kg"])
                if reason=="feeding_interval_gaps":
                    self.assertIsNone(report["feeding"]["consumed_kg"])

    async def test_growth_projection_lag_and_later_return_remain_explicit(self):
        self.enable_reports()
        animal,ration=await self.animal(),await self.ration()
        weights=await self.weights(animal)
        issue=await self.issue(animal)
        await self.req(self.supply_http,"feedings",self.feeding_body(animal,ration,issue))
        lag=await self.req(self.economics_http,"reports/growth-cost",params=self.growth_params(animal,weights))
        self.assertIn("supply_projection_incomplete",lag["reasons"])
        await self.relay()
        corrected=await self.req(self.supply_http,f"feed-lots/{issue['lot_id']}/movements",{
            "kind":"return","issue_id":issue["id"],"quantity":"1","unit":"kg","expected_version":2,
            "reason":"sealed material returned after original report","occurred_at":"2026-12-04T08:00:00Z"})
        await self.relay()
        report=await self.req(self.economics_http,"reports/growth-cost",params=self.growth_params(animal,weights))
        self.assertEqual(report["status"],"undetermined")
        self.assertIn("linked_issue_corrected",report["reasons"])
        self.assertIn(corrected["id"],report["provenance"].get("issue_correction_ids",[]))

    async def test_supply_rejects_wrong_target_mass_time_and_rechecks_live_authority(self):
        animal,other,ration=await self.animal(),await self.animal(),await self.ration()
        issue=await self.issue(animal)
        body=self.feeding_body(animal,ration,issue)
        for changes in ({"animal_id":other["id"]},{"provided":"5"},{"interval_start":MID},{"feed_issue_ids":[issue["id"],issue["id"]]}):
            await self.req(self.supply_http,"feedings",dict(body,**changes),status=422)
        recorded=await self.req(self.supply_http,"feedings",body,key="authenticated-replay")
        await self.req(self.supply_http,"feedings",body,key="authenticated-replay",token=self.other_token,status=403)
        revoked=await self.auth_client.post("/v1/logout",headers={"Authorization":"Bearer "+self.token})
        self.assertIn(revoked.status_code,(200,204))
        await self.req(self.supply_http,"feedings",body,key="authenticated-replay",status=401)
        self.assertEqual(recorded["linked_issue_snapshots"][0]["id"],issue["id"])

    async def session(self,animal,quantity="20",unit="L"):
        return await self.req(self.core_http,"milk/sessions",{"session_ref":str(uuid4()),"level":"individual",
            "subject_id":animal["id"],"species":animal["species"],"activity":"dairy","quantity":quantity,"unit":unit,
            "interval_start":START,"interval_end":END,"source":"recorded calibrated milking session","calibration_ref":"calibration-1"})

    async def disposition(self,session,version,kind,quantity):
        return await self.req(self.core_http,f"milk/sessions/{session['id']}/dispositions",{"expected_version":version,
            "disposition":kind,"quantity":quantity,"unit":session["unit"],"occurred_at":END,"source":"measured disposition",
            "reference":str(uuid4()),"reason":"recorded use"})

    async def allocate(self,center,species,activity,event_ids,**changes):
        policy=await self.req(self.economics_http,"allocation-policies",dict({"name":"Actual source attribution","period_start":START,
            "period_end":END,"basis":"actual_issue","source":"reviewed attribution sheet","centers":[{
                "center_id":center,"source":"production subject reference","weight":"1","species":species,"activity":activity}]},**changes))
        return await self.req(self.economics_http,"cost-allocations",{"policy_id":policy["id"],"policy_version":1,"source_event_ids":event_ids})

    async def test_milk_discard_cost_uses_session_center_and_effective_disposition(self):
        self.enable_reports()
        for species in ("goat","sheep","cattle"):
            with self.subTest(species=species):
                animal=await self.animal(species)
                session=await self.session(animal)
                excluded=await self.disposition(session,1,"excluded","5")
                await self.disposition(session,2,"calf_internal","3")
                await self.disposition(session,3,"delivered","12")
                issue=await self.issue(animal,cost="10.00")
                events=await self.relay()
                event=next(e["envelope"] for e in events if e["envelope"]["event_type"]=="feed_issue.recorded" and e["envelope"]["resource_id"]==issue["id"])
                allocation=await self.allocate(session["id"],species,"dairy",[event["event_id"]])
                report=await self.req(self.economics_http,"reports/milk-cost",params={"session_id":session["id"]})
                self.assertEqual((report["status"],report["produced_quantity"],report["excluded_quantity"]),("computed","20","5"))
                self.assertEqual(report["by_currency"][0]["documented_session_cost"],"10.00")
                self.assertEqual(report["by_currency"][0]["excluded_milk_cost"],"2.50")
                self.assertEqual(report["by_currency"][0]["calf_internal_cost"],"1.50")
                self.assertEqual(report["by_currency"][0]["cost_per_unit"],"0.5")
                self.assertEqual(report["provenance"]["allocation_ids"],[allocation["id"]])
                corrected=await self.req(self.core_http,f"milk/sessions/{session['id']}/corrections",{"expected_version":4,
                    "target_type":"disposition","target_id":excluded["id"],"quantity":"4","unit":"L","corrected_at":END,
                    "source":"reweighed disposition","reference":str(uuid4()),"reason":"recorded correction"})
                revised=await self.req(self.economics_http,"reports/milk-cost",params={"session_id":session["id"]})
                self.assertEqual(revised["by_currency"][0]["excluded_milk_cost"],"2.00")
                self.assertIn(corrected["id"],revised["provenance"]["milk_correction_ids"])
                self.assertFalse(revised["coverage"]["dispositions_complete"])
        self.assertEqual((await self.req(self.economics_http,"financial-records"))["items"],[])

    async def test_operational_report_connects_plan_execution_period_cost_and_mixed_species_once(self):
        self.enable_reports()
        group=await self.req(self.core_http,"groups",{"name":"Goat grazing group","species":"goat","counted_headcount":2,"effective_at":START})
        plan=await self.req(self.core_http,"grazing/plans",{"group_id":group["id"],"pasture":"North pasture","starts_at":START,
            "ends_at":END,"source":"recorded grazing plan"})
        await self.req(self.core_http,"grazing/assignments",{"plan_id":plan["id"],"effective_at":START,"ends_at":END,
            "source":"recorded field assignment","observed_headcount":2})
        task=await self.req(self.core_http,"tasks",{"title":"Check pasture water","due_at":MID,"source":"task sheet","plan_id":plan["id"]})
        execution=await self.req(self.core_http,f"tasks/{task['id']}/executions",{"occurred_at":MID,"source":"worker field report",
            "outcome":"completed","note":"Observation recorded"})
        ration=await self.ration(activity="maintenance")
        await self.req(self.supply_http,"feedings",{"group_id":group["id"],"ration_id":ration["id"],"ration_version":1,
            "activity":"maintenance","unit":"kg","provided":"4","leftover":"0.5","waste":"0.5","occurred_at":END,
            "interval_start":START,"interval_end":END,"source":"group aggregate mass measurements",
            "measurement_basis":"measured_mass_balance","coverage":"complete_interval"})
        material=await self.req(self.supply_http,"material-lots",{"kind":"material","product":"pasture maintenance material","batch_ref":"B-1",
            "supplier_ref":"S-1","source":"delivery receipt","location":"shed","received_at":START,"quantity":"4","unit":"kg",
            "total_cost":"8.00","currency":"SAR"})
        move=await self.req(self.supply_http,f"material-lots/{material['id']}/movements",{"kind":"issue","from_location":"shed",
            "quantity":"2","unit":"kg","expected_version":1,"occurred_at":MID,"reason":"recorded plan maintenance use"})
        for species,cost,currency in (("sheep","12.00","SAR"),("cattle","8.00","USD")):
            animal=await self.animal(species)
            ration=await self.ration(species,activity="maintenance")
            issue=await self.issue(animal,cost=cost,currency=currency)
            await self.req(self.supply_http,"feedings",self.feeding_body(animal,ration,issue))
        events=await self.relay()
        source=next(e["envelope"] for e in events if e["envelope"]["resource_id"]==move["id"])
        allocation=await self.allocate(plan["id"],"goat","maintenance",[source["event_id"]])
        report=await self.req(self.economics_http,"reports/operations",params={"from_at":START,"until_at":END})
        self.assertEqual(report["farm_id"],self.farm)
        plan_report=report["plans"][0]
        self.assertEqual(plan_report["plan_id"],plan["id"])
        self.assertEqual(plan_report["execution"]["completed_tasks"],1)
        self.assertEqual(plan_report["execution"]["execution_ids"],[execution["id"]])
        self.assertIsNone(plan_report["execution"]["actual_grazing_duration_seconds"])
        self.assertEqual(plan_report["denominator"]["total_headcount"],2)
        self.assertEqual(set(plan_report["missing_inputs"]),{"weather_ref","water_ref","dry_matter_ref"})
        self.assertEqual(plan_report["allocation_ids"],[allocation["id"]])
        costs={row["currency"]:row for row in report["by_currency"]}
        self.assertEqual((costs["SAR"]["direct_expense"],costs["SAR"]["allocated_expense"],costs["SAR"]["documented_expense"]),("12.00","4.00","16.00"))
        self.assertEqual(costs["USD"]["documented_expense"],"8.00")
        self.assertEqual({row["species"] for row in report["feeding_by_species_activity"]},{"goat","sheep","cattle"})
        self.assertTrue(all(row["consumed_kg"]=="3" for row in report["feeding_by_species_activity"]))
        self.assertIsNone(report["net_profit"])
        selected=await self.req(self.economics_http,"reports/operations",params={"from_at":START,"until_at":END,"plan_id":plan["id"],"species":"goat","activity":"maintenance"})
        self.assertEqual(selected["by_currency"][0]["documented_expense"],"4.00")
        self.assertEqual(len(selected["feeding_by_species_activity"]),1)
        self.assertEqual((await self.req(self.supply_http,"material-lots"))["items"][0]["remaining_quantity"],"2")

    async def test_full_growth_coverage_does_not_hide_overhanging_or_partial_extra_feeding(self):
        self.enable_reports()
        for changes,reason in (({"interval_start":"2026-11-30T08:00:00Z"},"feeding_interval_outside_weight_period"),
                               ({"coverage":"partial"},"feeding_coverage_incomplete")):
            with self.subTest(reason=reason):
                animal,ration=await self.animal(),await self.ration()
                weights=await self.weights(animal)
                first=await self.issue(animal)
                await self.req(self.supply_http,"feedings",self.feeding_body(animal,ration,first))
                additional=await self.issue(animal)
                await self.req(self.supply_http,"feedings",self.feeding_body(animal,ration,additional,**changes))
                await self.relay()
                result=await self.req(self.economics_http,"reports/growth-cost",params=self.growth_params(animal,weights))
                self.assertEqual(result["status"],"undetermined")
                self.assertIn(reason,result["reasons"])
                self.assertIsNone(result["feeding"]["consumed_kg"])
                self.assertTrue(all(item["cost_per_kg_gain"] is None for item in result["by_currency"]))

    async def test_feeding_interval_must_stay_inside_qualified_ration_period(self):
        animal=await self.animal()
        ration=await self.req(self.supply_http,"rations",{"name":"Qualified mid-period only","species":"goat","activity":"fattening",
            "state":"approved","source":"ration period sheet","components":[{"name":"hay","quantity":"4","unit":"kg"}],
            "valid_from":MID,"valid_until":"2026-12-04T08:00:00Z","analysis":{"source":"analysis","dry_matter_percent":"80"}})
        issue=await self.issue(animal)
        rejected=await self.req(self.supply_http,"feedings",self.feeding_body(animal,ration,issue),status=422)
        self.assertEqual(rejected["error"]["code"],"RATION_INTERVAL_MISMATCH")

    async def test_reports_reauthorize_and_cannot_fetch_cross_tenant_ids(self):
        self.enable_reports()
        animal,ration=await self.animal(),await self.ration()
        weights=await self.weights(animal)
        issue=await self.issue(animal)
        await self.req(self.supply_http,"feedings",self.feeding_body(animal,ration,issue))
        await self.relay()
        params=self.growth_params(animal,weights)
        await self.req(self.economics_http,"reports/growth-cost",params=params,token=self.other_token,status=403)
        await self.req(self.economics_http,"reports/growth-cost",params=params,token=self.other_token,farm=self.other["farm_id"],status=404)
        report=await self.req(self.economics_http,"reports/growth-cost",params=dict(params,consumed_kg="99999",gain_kg="1"))
        self.assertEqual(report["by_currency"][0]["cost_per_kg_gain"],"6")
        self.assertEqual((await self.req(self.economics_http,"reports/operations",params={"from_at":START,"until_at":END},
                                       token=self.other_token,farm=self.other["farm_id"]))["by_currency"],[])
        await self.auth_client.post("/v1/logout",headers={"Authorization":"Bearer "+self.token})
        await self.req(self.economics_http,"reports/growth-cost",params=params,status=401)

    async def test_operational_allocation_cannot_relabel_goat_plan_as_cattle(self):
        self.enable_reports()
        group=await self.req(self.core_http,"groups",{"name":"Goats","species":"goat","counted_headcount":None,"effective_at":START})
        plan=await self.req(self.core_http,"grazing/plans",{"group_id":group["id"],"pasture":"North","starts_at":START,"ends_at":END,"source":"plan"})
        animal=await self.animal()
        issue=await self.issue(animal)
        events=await self.relay()
        event=next(e["envelope"] for e in events if e["envelope"]["resource_id"]==issue["id"])
        await self.allocate(plan["id"],"cattle","maintenance",[event["event_id"]])
        report=await self.req(self.economics_http,"reports/operations",params={"from_at":START,"until_at":END})
        self.assertEqual(report["by_currency"][0]["allocated_expense"],"0.00")
        self.assertEqual(report["by_currency"][0]["unattributed_expense"],"12.00")
        self.assertEqual(report["allocation_reviews"][0]["reason"],"allocation_plan_dimensions_mismatch")
        self.assertIsNone(report["plans"][0]["denominator"]["total_headcount"])

    async def test_operational_correction_restates_origin_once_and_invalidates_old_allocation(self):
        self.enable_reports()
        animal,ration=await self.animal(),await self.ration()
        issue=await self.issue(animal)
        await self.req(self.supply_http,"feedings",self.feeding_body(animal,ration,issue))
        events=await self.relay()
        event=next(e["envelope"] for e in events if e["envelope"]["resource_id"]==issue["id"])
        allocation=await self.allocate("documented-center","goat","fattening",[event["event_id"]])
        correction=await self.req(self.supply_http,f"feed-lots/{issue['lot_id']}/movements",{"kind":"return","issue_id":issue["id"],
            "quantity":"1","unit":"kg","expected_version":2,"occurred_at":"2026-12-04T08:00:00Z","reason":"returned unused sealed material"})
        events=await self.relay()
        correction_event=next(e["envelope"] for e in events if e["envelope"]["resource_id"]==correction["id"])
        report=await self.req(self.economics_http,"reports/operations",params={"from_at":START,"until_at":END})
        self.assertEqual(report["by_currency"],[{"currency":"SAR","direct_expense":"0.00","allocated_expense":"0.00",
            "unattributed_expense":"9.00","documented_expense":"9.00"}])
        self.assertEqual(report["allocation_reviews"][0]["allocation_id"],allocation["id"])
        self.assertIn(correction_event["event_id"],report["provenance"]["correction_event_ids"])
        self.assertIsNone(report["feeding_by_species_activity"][0]["consumed_kg"])
        later=await self.req(self.economics_http,"reports/operations",params={"from_at":END,"until_at":"2026-12-06T08:00:00Z"})
        self.assertEqual(later["by_currency"],[])

    async def test_milk_wrong_target_zero_production_and_corrected_cost_stay_undetermined(self):
        self.enable_reports()
        first,other=await self.animal(),await self.animal()
        session=await self.session(first)
        await self.disposition(session,1,"excluded","5")
        issue=await self.issue(other)
        events=await self.relay()
        event=next(e["envelope"] for e in events if e["envelope"]["resource_id"]==issue["id"])
        await self.allocate(session["id"],"goat","dairy",[event["event_id"]])
        report=await self.req(self.economics_http,"reports/milk-cost",params={"session_id":session["id"]})
        self.assertIn("allocation_target_mismatch",report["reasons"])
        self.assertEqual(report["status"],"undetermined")
        zero=await self.session(other,quantity="0",unit="kg")
        zero_report=await self.req(self.economics_http,"reports/milk-cost",params={"session_id":zero["id"]})
        self.assertEqual(zero_report["status"],"undetermined")
        self.assertIn("nonpositive_production_quantity",zero_report["reasons"])
        third=await self.animal()
        good=await self.session(third)
        await self.disposition(good,1,"excluded","5")
        original=await self.issue(third)
        events=await self.relay()
        event=next(e["envelope"] for e in events if e["envelope"]["resource_id"]==original["id"])
        await self.allocate(good["id"],"goat","dairy",[event["event_id"]])
        await self.req(self.supply_http,f"feed-issues/{original['id']}/void",{"expected_version":1,"reason":"corrected posting"},status=200)
        await self.relay()
        corrected=await self.req(self.economics_http,"reports/milk-cost",params={"session_id":good["id"]})
        self.assertIn("allocated_source_corrected",corrected["reasons"])
        self.assertIsNone(corrected["by_currency"][0]["excluded_milk_cost"])
        self.assertTrue(corrected["provenance"]["source_correction_event_ids"])

    async def test_selecting_one_plan_cannot_hide_ambiguous_group_feeding_match(self):
        self.enable_reports()
        group=await self.req(self.core_http,"groups",{"name":"One shared group","species":"goat","counted_headcount":2,"effective_at":START})
        plans=[]
        for pasture in ("North","South"):
            plans.append(await self.req(self.core_http,"grazing/plans",{"group_id":group["id"],"pasture":pasture,
                "starts_at":START,"ends_at":END,"source":"recorded alternative"}))
        ration=await self.ration(activity="maintenance")
        feeding=await self.req(self.supply_http,"feedings",{"group_id":group["id"],"ration_id":ration["id"],"ration_version":1,
            "activity":"maintenance","unit":"kg","provided":"4","leftover":"0.5","waste":"0.5","occurred_at":END,
            "interval_start":START,"interval_end":END,"source":"aggregate group observation","measurement_basis":"measured_mass_balance",
            "coverage":"complete_interval"})
        await self.relay()
        report=await self.req(self.economics_http,"reports/operations",params={"from_at":START,"until_at":END,"plan_id":plans[0]["id"]})
        self.assertEqual(len(report["plans"]),1)
        self.assertEqual(report["plans"][0]["feeding_ids"],[])
        self.assertEqual(report["plans"][0]["ambiguous_feeding_ids"],[feeding["id"]])
        self.assertEqual(report["feeding_by_species_activity"],[])

    async def test_v6_persisted_feeding_receipt_keeps_original_retry_fingerprint(self):
        # A persisted v6 receipt fixture, with exactly v6's canonical input keys.
        body={"ration_id":str(uuid4()),"ration_version":1,"animal_id":str(uuid4()),"group_id":None,"occurred_at":END,
              "activity":"fattening","unit":"kg","planned":None,"provided":"4","leftover":"0.5","waste":"0.5"}
        original=dict(body,id=str(uuid4()),farm_id=self.farm,version=1,species="goat",consumed_kg="3",consumed_dm_kg=None,
                      consumed_per_head_kg="3",group_snapshot=None,recorded_at=END,recorded_by=self.owner["actor_id"])
        with self.supply.state.db.transaction() as con:
            con.execute("INSERT INTO idempotency VALUES (?,?,?,?,?,?,?,?)",(self.owner["actor_id"],self.owner["tenant_id"],self.farm,
                "feeding.record","persisted-v6-retry",fingerprint(body),canonical_json(original),END))
        replay=await self.req(self.supply_http,"feedings",body,key="persisted-v6-retry",status=200)
        self.assertEqual(replay,original)
        self.assertEqual((await self.req(self.supply_http,"feedings"))["items"],[])

    async def test_two_different_feeding_intents_cannot_link_one_issue_twice(self):
        animal,ration=await self.animal(),await self.ration()
        issue=await self.issue(animal)
        body=self.feeding_body(animal,ration,issue)
        async def submit():
            return await self.supply_http.post(f"/v1/farms/{self.farm}/feedings",json=body,
                headers={"Authorization":"Bearer "+self.token,"Idempotency-Key":str(uuid4())})
        replies=await asyncio.gather(submit(),submit())
        self.assertEqual(sorted(reply.status_code for reply in replies),[201,409])
        self.assertEqual(len((await self.req(self.supply_http,"feedings"))["items"]),1)

    async def test_out_of_window_plan_is_still_validated_as_an_allocation_target(self):
        self.enable_reports()
        group=await self.req(self.core_http,"groups",{"name":"Past plan group","species":"goat","counted_headcount":2,"effective_at":START})
        plan=await self.req(self.core_http,"grazing/plans",{"group_id":group["id"],"pasture":"North","starts_at":START,"ends_at":MID,"source":"earlier plan"})
        animal=await self.animal()
        issue=await self.issue(animal,when=MID)
        events=await self.relay()
        event=next(e["envelope"] for e in events if e["envelope"]["resource_id"]==issue["id"])
        await self.allocate(plan["id"],"goat","maintenance",[event["event_id"]],period_start=MID)
        for selected in (False,True):
            with self.subTest(plan_filter=selected):
                params={"from_at":MID,"until_at":END}
                if selected:
                    params["plan_id"]=plan["id"]
                report=await self.req(self.economics_http,"reports/operations",params=params)
                self.assertEqual(report["plans"],[])
                self.assertTrue(all(item["allocated_expense"]=="0.00" for item in report["by_currency"]))
                self.assertEqual([item["reason"] for item in report["allocation_reviews"]],["allocation_plan_dimensions_mismatch"])


class DecimalAggregationTests(unittest.TestCase):
    def test_read_model_accumulation_does_not_depend_on_ambient_decimal_precision(self):
        # Defensive read-model boundary: these high precision DM strings fit the
        # signed projection contract, but exceed current ration input precision.
        from services.economics.operational_report import feeding_summary
        from services.economics.app import timestamp
        rows=[{"id":str(i),"animal_id":str(uuid4()),"species":"goat","activity":"maintenance","unit":"kg",
               "interval_start":START,"interval_end":END,"coverage":"complete_interval","measurement_basis":"measured_mass_balance",
               "consumed_kg":"9223372036854.775807","consumed_dm_kg":"9223371944621.05543845224193",
               "ration_id":"legacy-precision","ration_version":1,
               "ration_evidence":{"analysis":{"source":"extended historical analysis","dry_matter_percent":"99.999999"}}}
              for i in range(1000)]
        report=feeding_summary(rows,{},timestamp(START),timestamp(END))
        self.assertEqual(report[0]["consumed_dm_kg"],"9223371944621055.43845224193")


if __name__ == "__main__":
    unittest.main()

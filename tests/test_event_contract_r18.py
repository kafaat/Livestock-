"""Regression: every producer fact must belong to its signed envelope before a receipt.

The producer key authenticates a service, not a farm. Each supply fact therefore
has to repeat the envelope's resource and farm, and the fields that Economics
later reads back from stored receipts must have their contract types at ingest.
"""
import os
import unittest
from unittest.mock import patch

from tests import test_economics_v6 as fixture
from tests import test_operations as legacy

FARM = legacy.FARM
ISSUE = {"id":"resource-a","farm_id":FARM,"animal_id":"animal-a","currency":"USD","cost":"0.05",
         "occurred_at":"2025-01-01T00:00:00Z"}

# One valid fact per supply event type, shaped like the real producer's record.
SUPPLY = {
    "feed_lot.received": {"receipt":{"id":"resource-a","farm_id":FARM,"total_cost":"10.00","currency":"USD"}},
    "feed_issue.recorded": {"issue":dict(ISSUE)},
    "feed_issue.voided": {"currency":"USD","restored_cost":"0.05","issue":dict(ISSUE)},
    "stock.movement_recorded": {"record":{"id":"resource-a","farm_id":FARM,"stock_direction":"decrease",
                                          "cost":"0.10","currency":"USD"}},
    "material_lot.received": {"record":{"id":"resource-a","farm_id":FARM,"total_cost":"4.00","currency":"USD"}},
    "material.movement_recorded": {"record":{"id":"resource-a","farm_id":FARM,"kind":"issue","cost":"1.00",
                                             "currency":"USD"}},
    "feeding.recorded": {"record":{"id":"resource-a","farm_id":FARM,"species":"goat","activity":"dairy",
                                   "consumed_kg":"2","consumed_dm_kg":"1"}},
    "ration.version_recorded": {"record":{"id":"resource-a","farm_id":FARM,"version":1}},
    "material.reconciliation_requested": {"record":{"id":"resource-a","farm_id":FARM,"version":1,"status":"pending"}},
    "material.reconciliation_corrected": {"record":{"id":"resource-a","farm_id":FARM,"version":2,"status":"pending"}},
}
FACT_KEY = {kind:next(k for k in payload if isinstance(payload[k],dict)) for kind,payload in SUPPLY.items()}


def copy(payload):
    return {k:(dict(v) if isinstance(v,dict) else v) for k,v in payload.items()}


class ProducerScopeContractTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.EconomicsTests.asyncSetUp
    event = fixture.EconomicsTests.event
    post_event = fixture.EconomicsTests.post_event

    async def assert_rejected_then_accepted(self,bad,good,producer="supply-service"):
        response = await self.post_event(bad,producer=producer)
        self.assertEqual(response.status_code,422,response.text)
        response = await self.post_event(good,producer=producer)
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(response.json()["replay"])

    async def test_every_supply_fact_requires_the_envelope_farm(self):
        for sequence,(kind,payload) in enumerate(SUPPLY.items(),1):
            for mutation in ("missing","foreign","wrong_id","not_object"):
                with self.subTest(kind=kind,mutation=mutation):
                    bad = copy(payload)
                    if mutation=="missing":
                        del bad[FACT_KEY[kind]]["farm_id"]
                    elif mutation=="foreign":
                        bad[FACT_KEY[kind]]["farm_id"]="foreign-farm"
                    elif mutation=="wrong_id":
                        bad[FACT_KEY[kind]]["id"]="another-resource"
                    else:
                        bad[FACT_KEY[kind]]=[bad[FACT_KEY[kind]]]
                    event = self.event(source_sequence=sequence,event_type=kind,payload=bad)
                    response = await self.post_event(event)
                    self.assertEqual(response.status_code,422,response.text)
            with self.subTest(kind=kind,mutation="valid"):
                event = self.event(source_sequence=sequence,event_type=kind,payload=copy(payload))
                response = await self.post_event(event)
                self.assertEqual(response.status_code,200,response.text)
                self.assertTrue((await self.post_event(event)).json()["replay"])

    async def test_issue_fields_read_by_reports_are_typed_at_ingest(self):
        for kind in ("feed_issue.recorded","feed_issue.voided"):
            for field,value in (("animal_id",None),("animal_id",{"id":"x"}),("animal_id",""),
                                ("occurred_at","yesterday"),("occurred_at","2025-01-01T00:00:00")):
                with self.subTest(kind=kind,field=field,value=value):
                    payload = copy(SUPPLY[kind])
                    payload["issue"][field]=value
                    response = await self.post_event(self.event(event_type=kind,payload=payload))
                    self.assertEqual(response.status_code,422,response.text)
        good = self.event(event_type="feed_issue.recorded",payload=copy(SUPPLY["feed_issue.recorded"]))
        self.assertEqual((await self.post_event(good)).status_code,200)

    async def test_stock_offset_links_must_be_identifiers(self):
        for field in ("issue_id","movement_id"):
            for value in ({"id":"issue"},["issue"],7,0,False):
                with self.subTest(field=field,value=value):
                    payload = copy(SUPPLY["stock.movement_recorded"])
                    payload["record"].update(stock_direction="increase",**{field:value})
                    response = await self.post_event(self.event(event_type="stock.movement_recorded",payload=payload))
                    self.assertEqual(response.status_code,422,response.text)
        payload = copy(SUPPLY["stock.movement_recorded"])
        payload["record"].update(stock_direction="increase",issue_id="issue-a")
        response = await self.post_event(self.event(event_type="stock.movement_recorded",payload=payload))
        self.assertEqual(response.status_code,200,response.text)
        # Supply stores "" for an omitted link and every report reads it as absent.
        payload = copy(SUPPLY["stock.movement_recorded"])
        payload["record"].update(id="movement-empty-links",stock_direction="decrease",issue_id="",movement_id="")
        response = await self.post_event(self.event(event_type="stock.movement_recorded",resource_id="movement-empty-links",source_sequence=2,operation_id="empty-links",
                                                    payload=payload))
        self.assertEqual(response.status_code,200,response.text)

    async def test_core_facts_must_name_their_envelope_resource(self):
        with patch.dict(os.environ,{"LIVESTOCK_CORE_EVENT_KEY_FILE":os.environ["LIVESTOCK_SUPPLY_EVENT_KEY_FILE"]}):
            def core(sequence,payload,kind="weight.recorded"):
                return self.event(producer="livestock-core",source_sequence=sequence,event_type=kind,payload=payload)
            for sequence,payload in enumerate(({},{"resource_id":"other"},{"resource_id":["resource-a"]}),1):
                with self.subTest(payload=payload):
                    response = await self.post_event(core(sequence,payload),producer="livestock-core")
                    self.assertEqual(response.status_code,422,response.text)
            bad = core(9,{"resource_id":"resource-a"},kind="tracking.measurement.recorded")
            self.assertEqual((await self.post_event(bad,producer="livestock-core")).status_code,422)
            await self.assert_rejected_then_accepted(core(10,{"resource_id":"resource-a","farm_id":"foreign-farm"}),
                                                     core(10,{"resource_id":"resource-a"}),producer="livestock-core")

    async def test_tracking_facts_must_belong_to_the_envelope_farm(self):
        with patch.dict(os.environ,{"LIVESTOCK_TRACKING_EVENT_KEY_FILE":os.environ["LIVESTOCK_SUPPLY_EVENT_KEY_FILE"]}):
            def tracking(payload,kind="tracking.measurement.recorded"):
                return self.event(producer="tracking-service",event_type=kind,payload=payload)
            good = {"id":"resource-a","farm_id":FARM,"version":1}
            for payload in ({"farm_id":FARM},dict(good,id="other"),dict(good,farm_id="foreign-farm"),
                            {"id":"resource-a"}):
                with self.subTest(payload=payload):
                    response = await self.post_event(tracking(payload),producer="tracking-service")
                    self.assertEqual(response.status_code,422,response.text)
            for kind in ("milk.observed","feeding.recorded","weight.recorded"):
                with self.subTest(kind=kind):
                    response = await self.post_event(tracking(dict(good),kind),producer="tracking-service")
                    self.assertEqual(response.status_code,422,response.text)
            response = await self.post_event(tracking(dict(good)),producer="tracking-service")
            self.assertEqual(response.status_code,200,response.text)

    async def test_receipts_accepted_before_the_stricter_contract_still_replay(self):
        legacy_record = {"id":"resource-a","species":"goat","activity":"dairy","consumed_kg":"2","consumed_dm_kg":None}
        event = self.event(event_type="feeding.recorded",payload={"record":legacy_record})
        # Simulate a receipt issued by an earlier release that did not require farm_id.
        with patch("services.economics.app.project",lambda _event:{"kind":"feeding"}):
            first = await self.post_event(event)
        self.assertEqual(first.status_code,200,first.text)
        replay = await self.post_event(event)
        self.assertEqual(replay.status_code,200,replay.text)
        self.assertEqual(replay.json(),dict(first.json(),replay=True))
        changed = self.event(event_id=event["event_id"],event_type="feeding.recorded",
                             payload={"record":dict(legacy_record,farm_id=FARM)})
        self.assertEqual((await self.post_event(changed)).status_code,409)


if __name__=="__main__":
    unittest.main()

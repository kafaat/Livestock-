"""Regression: malformed measurement facts must not acquire a receipt."""
import unittest
from tests import test_economics_v6 as fixture

class EventContractTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.EconomicsTests.asyncSetUp
    event = fixture.EconomicsTests.event
    post_event = fixture.EconomicsTests.post_event
    summary = fixture.EconomicsTests.summary
    send = fixture.EconomicsTests.send

    async def test_invalid_feeding_activity_rejected_before_receipt(self):
        record = {'id':'resource-a','farm_id':fixture.legacy.FARM,'species':'goat','activity':[], 'consumed_kg':'2','consumed_dm_kg':None}
        event = self.event(event_type='feeding.recorded',payload={'record':record})
        response = await self.post_event(event)
        self.assertEqual(response.status_code,422,response.text)
        record['activity']='dairy'
        response = await self.post_event(event)
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(response.json()['replay'])
        self.assertEqual((await self.post_event(event)).json()['replay'],True)

    async def test_invalid_milk_activity_rejected_before_receipt(self):
        import os
        from unittest.mock import patch
        payload = {'resource_id':'resource-a','species':'cattle','activity':{},'level':'tank',
                   'unit':'L','disposition':'produced','quantity':'8','measurement_status':'unknown_calibration'}
        event = self.event(producer='livestock-core',event_type='milk.observed',payload=payload)
        with patch.dict(os.environ,{'LIVESTOCK_CORE_EVENT_KEY_FILE':os.environ['LIVESTOCK_SUPPLY_EVENT_KEY_FILE']}):
            response = await self.post_event(event,producer='livestock-core')
            self.assertEqual(response.status_code,422,response.text)
            payload['activity']='dairy'  # feeding vocabulary, not herd's milk vocabulary
            response = await self.post_event(event,producer='livestock-core')
            self.assertEqual(response.status_code,422,response.text)
            payload['activity']='milk'
            response = await self.post_event(event,producer='livestock-core')
            self.assertEqual(response.status_code,200,response.text)
            self.assertFalse(response.json()['replay'])

    async def test_feeding_dry_matter_cannot_exceed_consumption(self):
        record = {'id':'resource-a','farm_id':fixture.legacy.FARM,'species':'goat','activity':'dairy',
                  'consumed_kg':'2','consumed_dm_kg':'3'}
        event = self.event(event_type='feeding.recorded',payload={'record':record})
        self.assertEqual((await self.post_event(event)).status_code,422)
        record['consumed_kg']=None
        self.assertEqual((await self.post_event(event)).status_code,422)
        record['consumed_kg']='3'
        response=await self.post_event(event)
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(response.json()['replay'])
        self.assertTrue((await self.post_event(event)).json()['replay'])

    async def test_feeding_foreign_farm_rejected_before_receipt(self):
        record = {'id':'resource-a','farm_id':'foreign-farm','species':'goat',
                  'activity':'dairy','consumed_kg':'2','consumed_dm_kg':'1'}
        event = self.event(event_type='feeding.recorded',payload={'record':record})
        response = await self.post_event(event)
        self.assertEqual(response.status_code,422,response.text)
        record['farm_id']=event['farm_id']
        response = await self.post_event(event)
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(response.json()['replay'])
        self.assertTrue((await self.post_event(event)).json()['replay'])

    async def test_material_transfer_foreign_farm_rejected_before_receipt(self):
        record = {'id':'resource-a','farm_id':'foreign-farm','kind':'transfer',
                  'lot_id':'lot-a','lot_version':2,'material_kind':'feed',
                  'from_location':'store','to_location':'field','quantity':'1','unit':'kg',
                  'occurred_at':'2025-01-01T00:00:00Z','currency':'USD','cost':'0.00'}
        event = self.event(event_type='material.movement_recorded',payload={'record':record})
        response = await self.post_event(event)
        self.assertEqual(response.status_code,422,response.text)
        record['farm_id']=event['farm_id']
        response = await self.post_event(event)
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(response.json()['replay'])
        self.assertTrue((await self.post_event(event)).json()['replay'])

class MilkVocabularyContractTests(unittest.TestCase):
    def test_economics_accepts_exactly_herds_milk_activities(self):
        from typing import get_args
        from services.economics.app import MILK_ACTIVITIES
        from services.herd.contracts import Milk
        herd = {a for arg in get_args(Milk.model_fields['activity'].annotation) for a in get_args(arg)}
        self.assertEqual(set(MILK_ACTIVITIES), herd)
        self.assertEqual(len(MILK_ACTIVITIES), len(herd))

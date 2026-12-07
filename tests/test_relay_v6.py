"""Automatic relay at two loopback HTTP listeners with separate durable databases."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx

from services.economics.app import create_app as economics
from services.operations.app import create_app as supply
from tests import test_operations as legacy
from tests.test_economics_v6 import serve


class RelayTests(unittest.TestCase):
    def test_startup_delivers_only_configured_farms_and_recovers_after_lost_ack(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            key=root/"key"
            key.write_text(os.urandom(40).hex())
            key.chmod(0o600)
            scopes=root/"scopes.json"
            scopes.write_text(json.dumps([{"tenant_id":"tenant-a","farm_id":legacy.FARM}]))
            scopes.chmod(0o600)
            access=legacy.AccessDouble()
            consumer=economics(root/"economics.sqlite",access)
            first=True
            async def consumer_with_loss(scope,receive,send):
                nonlocal first
                if scope["type"]=="http" and scope["path"]=="/internal/v1/events" and first:
                    first=False
                    async def lost(message):
                        if message["type"]=="http.response.start":
                            message=dict(message,status=503)
                        await send(message)
                    return await consumer(scope,receive,lost)
                return await consumer(scope,receive,send)
            with serve(consumer_with_loss) as econ_url, patch.dict(os.environ,{
                    "LIVESTOCK_ECONOMICS_URL":econ_url,"LIVESTOCK_SUPPLY_EVENT_KEY_FILE":str(key),
                    "LIVESTOCK_OUTBOX_SCOPES_FILE":str(scopes)}):
                app=supply(root/"supply.sqlite",access,legacy.HerdDouble(access))
                with serve(app,lifespan="on") as supply_url,httpx.Client(base_url=supply_url,trust_env=False) as client:
                    headers={"Authorization":"Bearer "+legacy.OWNER,"Idempotency-Key":"relay-receipt-1"}
                    for farm in (legacy.FARM,legacy.OTHER_FARM):
                        r=client.post(f"/v1/farms/{farm}/feed-lots",headers=headers,json=legacy.OperationsTests.lot_body(self))
                        self.assertEqual(r.status_code,201,r.text)
                    deadline=time.monotonic()+10
                    while True:
                        state=client.get(legacy.BASE+"/outbox",headers=headers).json()["items"][0]
                        if state["acknowledged_at"] or time.monotonic()>=deadline:
                            break
                        time.sleep(.15)
                    self.assertTrue(state["acknowledged_at"],state)
                    self.assertEqual(state["attempts"],2)
                    other=client.get(f"/v1/farms/{legacy.OTHER_FARM}/outbox",headers=headers).json()["items"][0]
                    self.assertEqual(other["attempts"],0)
                    r=httpx.get(econ_url+legacy.BASE+"/reports/summary",headers=headers,trust_env=False)
                    self.assertEqual(r.json()["by_currency"][0]["acquisition_cost"],"23.45")
                    self.assertEqual(r.json()["coverage"]["supply-service"]["confirmed_count"],1)

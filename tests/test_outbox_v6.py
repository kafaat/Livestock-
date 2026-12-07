"""Supply owner outbox at a real SQLite/ASGI boundary."""
from contextlib import closing
import sqlite3
import unittest

from tests import test_operations as legacy


class OutboxTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = legacy.OperationsTests.asyncSetUp
    asyncTearDown = legacy.OperationsTests.asyncTearDown
    make_client = legacy.OperationsTests.make_client
    send = legacy.OperationsTests.send
    lot = legacy.OperationsTests.lot
    lot_body = legacy.OperationsTests.lot_body

    async def test_only_committed_scoped_facts_can_be_dispatched(self):
        lot = await self.lot(key="receipt-stable")
        result = await self.send("GET", legacy.BASE + "/outbox")
        self.assertEqual(result.status_code, 200, result.text)
        item, = result.json()["items"]
        event = item["envelope"]
        self.assertEqual((event["producer"], event["resource_id"], event["operation_id"]),
                         ("supply-service", lot["id"], "receipt-stable"))
        self.assertEqual(event["payload"]["receipt"]["total_cost"], "23.45")
        self.assertIsNone(item["acknowledged_at"])
        body = {"event_id": event["event_id"]}
        self.assertEqual((await self.send("POST", legacy.BASE+"/outbox/dispatch",
                                          dict(body, payload={}))).status_code, 422)
        self.assertEqual((await self.send("POST", legacy.BASE+"/outbox/dispatch",
                                          body, token=legacy.OTHER_TENANT)).status_code, 404)
        self.assertEqual((await self.send("POST", legacy.BASE+"/outbox/dispatch", body)).status_code, 503)
        self.assertEqual((await self.send("GET", legacy.BASE+"/outbox")).json()["items"][0]["attempts"], 1)
        with closing(sqlite3.connect(self.db_path)) as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE domain_outbox SET envelope_json='{}'")

    async def test_untransmittable_envelope_does_not_commit_permanently_pending_recipe(self):
        # The input alone fits 64 KiB, but the complete source envelope must fit the consumer's bound.
        recipe={"name":"recipe","species":"goat","activity":"dairy","state":"approved","source":"signed sheet",
                "components":[{"name":"ع"*239+str(i),"quantity":"1","unit":"kg"} for i in range(80)]}
        r=await self.send("POST",legacy.BASE+"/rations",recipe)
        self.assertIn(r.status_code,{201,413},r.text[:150])
        events=(await self.send("GET",legacy.BASE+"/outbox")).json()["items"]
        if r.status_code==201:
            from common.db import canonical_json
            self.assertLessEqual(len(canonical_json(events[0]["envelope"]).encode()),65536)
        else:
            self.assertEqual(events,[])
            self.assertEqual((await self.send("GET",legacy.BASE+"/rations")).json()["items"],[])

"""Independent release regressions over real Access and owned service databases.

HTTP uses ASGI transports; these are component integration witnesses, not native
TCP, PostgreSQL, container, provider, or field acceptance. Signed projections use
the actual committed Supply outbox envelopes and a task-owned private key.
"""
import asyncio
from datetime import datetime, timezone
from decimal import Decimal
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
from common.db import canonical_json
from common.outbox import signature
from services.access.app import create_app as access_app, provision
from services.economics.app import create_app as economics_app
from services.herd.app import create_app as core_app
from services.operations.app import create_app as supply_app
from services.tracking.app import create_app as tracking_app
from services.web.app import create_app as web_app


NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
T0 = "2026-12-01T08:00:00Z"
T1 = "2026-12-02T08:00:00Z"
T2 = "2026-12-03T08:00:00Z"
PASSWORD = "independent-synthetic-local-pass"


class IndependentReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.access_db = self.root / "access.sqlite3"
        self.owner = provision(self.access_db, username="owner", password=PASSWORD, display_name="مالك")
        self.farm = self.owner["farm_id"]
        access = access_app(self.access_db, clock=lambda: NOW)
        self.identity = self.client(access, "access")
        self.token = (await self.identity.post("/v1/login", json={"username": "owner", "password": PASSWORD})).json()["access_token"]
        authority = AccessClient("http://access", transport=httpx.ASGITransport(app=access))
        core = core_app(self.root / "core.sqlite3", authority, clock=lambda: NOW)
        core_client = HerdClient("http://core", transport=httpx.ASGITransport(app=core))
        self.apps = {
            "core": core,
            "supply": supply_app(self.root / "supply.sqlite3", authority, core_client, clock=lambda: NOW),
            "economics": economics_app(self.root / "economics.sqlite3", authority, clock=lambda: NOW),
            "tracking": tracking_app(self.root / "tracking.sqlite3", authority, core_client, clock=lambda: NOW),
        }
        self.services = {name: self.client(app, name) for name, app in self.apps.items()}
        self.apps["access"] = access
        self.signing_key = secrets.token_hex(40).encode()
        key_file = self.root / "supply.key"
        key_file.write_bytes(self.signing_key)
        key_file.chmod(0o600)
        self.enterContext(patch.dict(os.environ, {"LIVESTOCK_SUPPLY_EVENT_KEY_FILE": str(key_file)}))

    def client(self, app, name):
        result = httpx.AsyncClient(base_url="http://" + name, transport=httpx.ASGITransport(app=app))
        self.addAsyncCleanup(result.aclose)
        return result

    async def request(self, service, path, body=None, *, status=None, token=None, key=None, farm=None):
        response = await self.services[service].request(
            "GET" if body is None else "POST", f"/v1/farms/{farm or self.farm}/{path}",
            headers={"Authorization": "Bearer " + (token or self.token), "Idempotency-Key": key or str(uuid4())},
            **({} if body is None else {"json": body}),
        )
        if status is not None:
            self.assertEqual(response.status_code, status, response.text)
        return response

    async def animal(self, *, birth=None):
        response = await self.request("core", "animals", {
            "tag": "ANIMAL-" + str(uuid4())[:8], "species": "goat", "sex": "female", "breed": None,
            "birth": birth or {"mode": "unknown"}, "dam_id": None, "sire_id": None,
        }, status=201)
        return response.json()

    async def lot(self):
        return (await self.request("supply", "feed-lots", {
            "name": "independent feed", "quantity": "3", "unit": "kg", "total_cost": "0.05",
            "currency": "SAR", "received_at": T0,
        }, status=201)).json()

    async def project_supply(self):
        items = (await self.request("supply", "outbox", status=200)).json()["items"]
        for item in items:
            raw = canonical_json(item["envelope"]).encode()
            stamp = str(int(time.time()))
            response = await self.services["economics"].post("/internal/v1/events", content=raw, headers={
                "Content-Type": "application/json", "X-Event-Producer": "supply-service", "X-Event-Timestamp": stamp,
                "X-Event-Signature": signature(self.signing_key, stamp, raw),
            })
            self.assertEqual(response.status_code, 200, response.text)
        return items

    async def test_feeding_before_known_birth_is_rejected_without_committed_fact(self):
        animal = await self.animal(birth={"mode": "known", "date": "2026-12-05"})
        ration = (await self.request("supply", "rations", {
            "name": "documented recipe", "species": "goat", "activity": "maintenance", "state": "approved",
            "source": "local witness", "components": [{"name": "feed", "quantity": "1", "unit": "kg"}],
        }, status=201)).json()
        await self.request("supply", "feedings", {
            "ration_id": ration["id"], "ration_version": 1, "animal_id": animal["id"], "occurred_at": T1,
            "activity": "maintenance", "unit": "kg", "provided": "1", "leftover": "0", "waste": "0",
        }, status=422)
        self.assertEqual((await self.request("supply", "feedings", status=200)).json()["items"], [])
        outbox = (await self.request("supply", "outbox", status=200)).json()["items"]
        self.assertNotIn("feeding.recorded", [item["envelope"]["event_type"] for item in outbox])

    async def test_stock_adjustment_requires_explicit_direction_and_preserves_balance_on_rejection(self):
        lot = await self.lot()
        await self.request("supply", f"feed-lots/{lot['id']}/movements", {
            "kind": "adjustment", "quantity": "1", "unit": "kg", "reason": "count reconciliation",
            "expected_version": 1, "occurred_at": T1,
        }, status=422)
        saved = (await self.request("supply", "feed-lots", status=200)).json()["items"][0]
        self.assertEqual(Decimal(saved["remaining_quantity_kg"]), Decimal("3"))
        self.assertEqual(saved["remaining_cost"], "0.05")
        self.assertEqual(saved["version"], 1)

    async def test_health_text_is_denied_to_viewer_and_absent_from_generic_outbox(self):
        animal = await self.animal()
        secret_description = "private-clinical-fixture-" + str(uuid4())
        record = (await self.request("core", "health/records", {
            "animal_id": animal["id"], "kind": "diagnosis", "description": secret_description,
            "occurred_at": T1, "source": "human veterinary record",
        }, status=201)).json()
        provision(self.access_db, username="viewer", password=PASSWORD, display_name="قارئ", role="viewer",
                  tenant_id=self.owner["tenant_id"], farm_id=self.farm)
        viewer = (await self.identity.post("/v1/login", json={"username": "viewer", "password": PASSWORD})).json()["access_token"]
        await self.request("core", f"health/records/{record['id']}", token=viewer, status=403)
        await self.request("core", "health/records", token=viewer, status=403)
        for path in ("outbox", f"animals/{animal['id']}/history"):
            response = await self.request("core", path, token=viewer, status=200)
            self.assertNotIn(secret_description, response.text)

    async def test_confirmed_administration_survives_stock_shortage_with_pending_reconciliation(self):
        animal = await self.animal()
        lot = (await self.request("supply", "material-lots", {
            "kind": "medication", "product": "product-local", "batch_ref": "batch-local", "supplier_ref": "supplier-local",
            "source": "receipt", "location": "store", "received_at": T0, "quantity": "3", "unit": "mL",
            "total_cost": "0.05", "currency": "SAR",
        }, status=201)).json()
        admin = (await self.request("core", "health/records", {
            "animal_id": animal["id"], "kind": "administration", "description": "actual human attestation",
            "occurred_at": T1, "source": "operator witness", "product": "product-local", "product_lot_ref": lot["id"],
            "quantity": "4", "unit": "mL",
        }, status=201)).json()
        reconciliation = (await self.request("supply", "material-reconciliations", {
            "lot_id": lot["id"], "administration_id": admin["id"], "from_location": "store", "reason": "match actual event",
        }, status=201)).json()
        await self.request("supply", f"material-reconciliations/{reconciliation['id']}/resolve", {"expected_version": 1}, status=409)
        self.assertEqual((await self.request("core", f"health/records/{admin['id']}", status=200)).json(), admin)
        pending = (await self.request("supply", "material-reconciliations", status=200)).json()["items"][0]
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(pending["movement_id"])
        balance = (await self.request("supply", "material-lots", status=200)).json()["items"][0]
        self.assertEqual(Decimal(balance["remaining_quantity"]), Decimal("3"))
        self.assertEqual(balance["remaining_cost"], "0.05")
        events = await self.project_supply()
        self.assertEqual([item["envelope"]["event_type"] for item in events],
                         ["material_lot.received", "material.reconciliation_requested"])
        summary = (await self.request("economics", "reports/summary", status=200)).json()["by_currency"][0]
        self.assertEqual(summary["material_acquisition"], "0.05")
        self.assertEqual(summary["material_expense"], "0.00")

    async def test_real_source_allocation_rounding_race_partial_return_and_void_conserve_value(self):
        animal, lot = await self.animal(), await self.lot()
        issue = (await self.request("supply", "feed-issues", {
            "animal_id": animal["id"], "lot_id": lot["id"], "quantity": "3", "unit": "kg", "occurred_at": T1, "note": None,
        }, status=201)).json()
        events = await self.project_supply()
        policy = (await self.request("economics", "allocation-policies", {
            "name": "three equally documented centers", "period_start": T0, "period_end": NOW.isoformat(),
            "basis": "head_days", "source": "local head-day sheet",
            "centers": [{"center_id": center, "weight": "1", "source": "head-day sheet " + center} for center in ("A", "B", "C")],
        }, status=201)).json()
        allocation = {"policy_id": policy["id"], "policy_version": 1,
                      "source_event_ids": [events[0]["envelope"]["event_id"]]}
        await self.request("economics", "cost-allocations", allocation, status=422)
        allocation["source_event_ids"] = [events[1]["envelope"]["event_id"]]
        keys = [str(uuid4()), str(uuid4())]
        raced = await asyncio.gather(*(self.request("economics", "cost-allocations", allocation, key=key) for key in keys))
        self.assertEqual(sorted(response.status_code for response in raced), [201, 409], [response.text for response in raced])
        winner = next(i for i, response in enumerate(raced) if response.status_code == 201)
        receipt = raced[winner].json()
        self.assertEqual(receipt["sources"][0]["by_center"], {"A": "0.02", "B": "0.02", "C": "0.01"})
        replay = await self.request("economics", "cost-allocations", allocation, key=keys[winner], status=200)
        self.assertEqual(replay.json(), receipt)
        await self.request("supply", f"feed-lots/{lot['id']}/movements", {
            "kind": "return", "quantity": "1", "unit": "kg", "issue_id": issue["id"], "expected_version": 2,
            "occurred_at": T2, "reason": "observed unopened return",
        }, status=201)
        await self.project_supply()
        allocated = (await self.request("economics", "cost-allocations", status=200)).json()["items"]
        self.assertEqual(len(allocated), 1)
        self.assertEqual(allocated[0]["status"], "requires_review")
        self.assertEqual(allocated[0]["sources"][0]["amount"], "0.05")
        summary = (await self.request("economics", "reports/summary", status=200)).json()["by_currency"][0]
        self.assertEqual(summary["feed_expense"], "0.03")
        await self.request("supply", f"feed-issues/{issue['id']}/void", {
            "expected_version": 2, "reason": "remaining issue corrected",
        }, status=200)
        events = await self.project_supply()
        self.assertEqual(len(events), 4)
        await self.project_supply()
        summary = (await self.request("economics", "reports/summary", status=200)).json()
        self.assertEqual(summary["coverage"]["supply-service"]["confirmed_count"], 4)
        self.assertEqual(summary["by_currency"][0]["acquisition_cost"], "0.05")
        self.assertEqual(summary["by_currency"][0]["feed_expense"], "0.00")
        saved = (await self.request("supply", "feed-lots", status=200)).json()["items"][0]
        self.assertEqual(Decimal(saved["remaining_quantity_kg"]), Decimal("3"))
        self.assertEqual(saved["remaining_cost"], "0.05")

    async def test_restated_period_applies_later_cost_and_revenue_voids_consistently(self):
        animal, lot = await self.animal(), await self.lot()
        issue = (await self.request("supply", "feed-issues", {
            "animal_id": animal["id"], "lot_id": lot["id"], "quantity": "3", "unit": "kg", "occurred_at": T1, "note": None,
        }, status=201)).json()
        sale = (await self.request("economics", "financial-records", {
            "kind": "sale", "ledger_owner": "local_operational", "occurred_at": T1,
            "reference": "sale-to-correct", "currency": "SAR", "amount": "0.10",
        }, status=201)).json()
        await self.project_supply()
        path = "reports/period?from_at=2026-12-01T00:00:00Z&until_at=2026-12-04T00:00:00Z&revenue_basis=sale"
        before = (await self.request("economics", path, status=200)).json()
        self.assertEqual(before["by_currency"][0]["documented_contribution"], "0.05")
        await self.request("supply", f"feed-issues/{issue['id']}/void", {
            "expected_version": 1, "reason": "wrongly entered issue",
        }, status=200)
        await self.request("economics", f"financial-records/{sale['id']}/reverse", {
            "expected_version": 1, "reason": "wrongly entered sale",
        }, status=201)
        await self.project_supply()
        after = (await self.request("economics", path, status=200)).json()
        self.assertEqual(after["corrections"], "restated_to_latest_confirmed_records")
        self.assertEqual(after["by_currency"][0]["recorded_revenue"], "0.00")
        self.assertEqual(after["by_currency"][0]["confirmed_direct_expense"], "0.00")
        self.assertEqual(after["by_currency"][0]["documented_contribution"], "0.00")

    async def test_four_owners_enforce_live_roles_and_other_farm_scope(self):
        animal = await self.animal()
        await self.lot()
        await self.request("tracking", "devices", {
            "external_id": "local-device", "provider": "local-import", "name": "observation fixture",
            "qualified_species": ["goat"], "source_reference": "local observation contract",
        }, status=201)
        await self.request("economics", "financial-records", {
            "kind": "sale", "ledger_owner": "local_operational", "occurred_at": T1,
            "reference": "sale-local", "currency": "SAR", "amount": "1.00",
        }, status=201)
        provision(self.access_db, username="viewer", password=PASSWORD, display_name="قارئ", role="viewer",
                  tenant_id=self.owner["tenant_id"], farm_id=self.farm)
        other = provision(self.access_db, username="other", password=PASSWORD, display_name="آخر")
        provision(self.access_db, username="partner", password=PASSWORD, display_name="شريك", role="collaborator",
                  tenant_id=self.owner["tenant_id"], farm_id=self.farm)
        tokens = {}
        for username in ("viewer", "other", "partner"):
            response = await self.identity.post("/v1/login", json={"username": username, "password": PASSWORD})
            self.assertEqual(response.status_code, 200, response.text)
            tokens[username] = response.json()["access_token"]
        for service, path in (("core", "animals"), ("supply", "feed-lots"),
                              ("tracking", "devices"), ("economics", "financial-records")):
            await self.request(service, path, token=tokens["viewer"], status=200)
            await self.request(service, path, token=tokens["other"], status=403)
            await self.request(service, path, token=tokens["partner"], status=403)
            own = await self.request(service, path, token=tokens["other"], farm=other["farm_id"], status=200)
            self.assertEqual(own.json()["items"], [])
        for service, path, body in (
            ("core", f"animals/{animal['id']}/weights", {"quantity": "1", "unit": "kg", "observed_at": T1,
                                                        "method": "scale", "source": "local"}),
            ("supply", "feed-lots", {"name": "denied", "quantity": "1", "unit": "kg", "total_cost": "1.00",
                                      "currency": "SAR", "received_at": T0}),
            ("tracking", "devices", {"external_id": "denied", "provider": "local", "name": "fixture",
                                       "qualified_species": ["goat"], "source_reference": "local contract"}),
            ("economics", "financial-records", {"kind": "sale", "ledger_owner": "local_operational", "occurred_at": T1,
                                                  "reference": "denied", "currency": "SAR", "amount": "1.00"}),
        ):
            await self.request(service, path, body, token=tokens["viewer"], status=403)
        for service, path in (("core", "shared/animals"), ("core", "shared/tasks"), ("tracking", "shared/map")):
            response = await self.request(service, path, token=tokens["partner"], status=200)
            self.assertEqual(response.json()["items"], [])

    async def test_real_bff_shared_map_requires_explicit_location_grant_and_honors_revocation(self):
        animals = [await self.animal(), await self.animal()]
        private_values = []
        for i, animal in enumerate(animals):
            provider = "private-provider-" + str(i)
            external = "private-external-" + str(i)
            device = (await self.request("tracking", "devices", {
                "external_id": external, "provider": provider, "name": "fixture " + str(i),
                "qualified_species": ["goat"], "source_reference": "private provider contract",
            }, status=201)).json()
            assignment = (await self.request("tracking", "device-assignments", {
                "device_id": device["id"], "animal_id": animal["id"], "effective_from": T0,
                "expected_version": 1, "reason": "observed attachment",
            }, status=201)).json()
            provider_event = "private-observation-" + str(i)
            await self.request("tracking", "telemetry:batch", {"events": [{
                "device_id": device["id"], "provider_event_id": provider_event, "observed_at": T1,
                "kind": "position", "latitude": "15." + str(i), "longitude": "44." + str(i), "accuracy_m": "4",
            }]}, status=201)
            private_values.extend([provider, external, device["id"], assignment["id"], provider_event])
        partner = provision(self.access_db, username="map-partner", password=PASSWORD, display_name="شريك",
                            role="collaborator", tenant_id=self.owner["tenant_id"], farm_id=self.farm)
        origin = "http://127.0.0.1:8080"
        gateway = web_app(access_url="http://access", herd_url="http://core", operations_url="http://supply",
                          economics_url="http://economics", tracking_url="http://tracking", public_origin=origin,
                          allow_insecure_local=True, transports={
                              target: httpx.ASGITransport(app=self.apps[source]) for target, source in
                              (("access", "access"), ("herd", "core"), ("operations", "supply"),
                               ("economics", "economics"), ("tracking", "tracking"))
                          })
        owner_web, partner_web = self.client(gateway, "127.0.0.1:8080"), self.client(gateway, "127.0.0.1:8080")
        logins = []
        for client, username in ((owner_web, "owner"), (partner_web, "map-partner")):
            login = await client.post("/api/login", json={"username": username, "password": PASSWORD}, headers={"Origin": origin})
            self.assertEqual(login.status_code, 200, login.text)
            self.assertNotIn("access_token", login.json())
            logins.append(login.json())

        async def owner_write(path, body):
            response = await owner_web.post(f"/api/farms/{self.farm}/{path}", json=body, headers={
                "Origin": origin, "X-CSRF-Token": logins[0]["csrf_token"], "Idempotency-Key": str(uuid4()),
            })
            self.assertEqual(response.status_code, 201, response.text)
            return response.json()

        async def shared_map():
            response = await partner_web.get("/v1/livestock/shared/map", params={"farm_id": self.farm})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")
            for value in [animals[1]["id"], *private_values, self.owner["actor_id"]]:
                self.assertNotIn(value, response.text)
            return response.json()

        self.assertEqual((await shared_map())["items"], [])
        grant_body = {"grantee_id": partner["actor_id"], "resource_type": "animal", "resource_id": animals[0]["id"],
                      "valid_from": T0, "valid_until": "2026-12-10T00:00:00Z", "can_execute": False,
                      "source": "explicit owner grant", "reason": "cooperative task"}
        identity_grant = await owner_write("sharing/grants", grant_body)
        self.assertFalse(identity_grant["can_locate"])
        identities = await partner_web.get("/v1/livestock/shared/animals", params={"farm_id": self.farm})
        self.assertEqual(identities.status_code, 200, identities.text)
        self.assertEqual([item["id"] for item in identities.json()["items"]], [animals[0]["id"]])
        self.assertEqual((await shared_map())["items"], [])
        await owner_write(f"sharing/grants/{identity_grant['id']}/revoke", {"expected_version": 1, "reason": "replace scope"})
        located_grant = await owner_write("sharing/grants", dict(grant_body, can_locate=True))
        visible = (await shared_map())["items"]
        self.assertEqual(len(visible), 1)
        self.assertEqual(visible[0]["animal_id"], animals[0]["id"])
        self.assertEqual((visible[0]["latitude"], visible[0]["longitude"]), ("15.0", "44.0"))
        self.assertEqual(set(visible[0]), {"animal_id", "latitude", "longitude", "accuracy_m", "observed_at",
                                           "age_seconds", "status", "stale_after_seconds", "motion_state"})
        denied = await partner_web.get("/v1/livestock/map", params={"farm_id": self.farm})
        self.assertEqual(denied.status_code, 403, denied.text)
        await owner_write(f"sharing/grants/{located_grant['id']}/revoke", {"expected_version": 1, "reason": "finished task"})
        self.assertEqual((await shared_map())["items"], [])


if __name__ == "__main__":
    unittest.main()

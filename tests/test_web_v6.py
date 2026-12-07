"""Public HTTP contracts using real session, role, owner DB and bounded proxies."""
import base64
import hashlib
from urllib.parse import parse_qs, urlsplit
import unittest
from uuid import uuid4

import httpx

from tests import test_integration as integration
from tests import test_oidc_v6 as oidc
from services.web.app import create_app

ORIGIN = integration.ORIGIN


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = integration.ServiceIntegrationTests.asyncSetUp
    asyncTearDown = integration.ServiceIntegrationTests.asyncTearDown
    build_apps = integration.ServiceIntegrationTests.build_apps
    login = integration.ServiceIntegrationTests.login
    headers = integration.ServiceIntegrationTests.headers
    path = integration.ServiceIntegrationTests.path
    animal = integration.ServiceIntegrationTests.animal

    async def test_flat_key_and_scoped_mapping_use_current_permissions(self):
        path = "/v1/livestock/groups"
        params = {"farm_id":self.farm}
        headers = {"Origin":ORIGIN,"X-CSRF-Token":self.csrf}
        body = {"operation_id":"create-group-01","name":"Small herd","species":"goat","counted_headcount":4,
                "effective_at":"2026-01-03T08:00:00Z"}
        r = await self.client.post(path,params=params,json=body,headers=headers)
        self.assertEqual(r.status_code,201,r.text)
        group = r.json()["group_id"]
        self.assertEqual((await self.client.post(path,params=params,json=body,headers=headers)).json()["group_id"],group)
        self.assertEqual((await self.client.post(path,params=params,json=body,headers=dict(headers,**{"Idempotency-Key":"another-key"}))).status_code,409)
        snapshot = await self.client.get(path+"/"+group+"/snapshot",params=dict(params,as_of="2026-01-03T09:00:00+00:00"))
        self.assertEqual(snapshot.status_code,200,snapshot.text)
        self.assertEqual(snapshot.json()["as_of"],"2026-01-03T09:00:00+00:00")
        self.assertEqual((await self.client.get(path,params=dict(params,tenant_id="other"))).status_code,422)
        self.assertEqual((await self.client.get(path,params=[("farm_id",self.farm),("farm_id",self.farm)])).status_code,422)
        self.assertEqual((await self.client.get(path)).status_code,422)
        self.assertEqual((await self.client.get(path,params={"farm_id":self.other["farm_id"]})).status_code,403)
        self.assertEqual((await self.client.get("/v1/livestock/internal/v1/events",params=params)).status_code,404)
        self.assertEqual((await self.client.get("/v1/livestock/map",params=params)).status_code,503)
        self.assertEqual((await self.client.get("/v1/livestock/sahool/context",params=params)).status_code,503)
        await self.login("viewer")
        self.assertEqual((await self.client.post(path,params=params,json=body,headers=self.headers("create-group-01"))).status_code,403)

    async def test_attachment_bytes_over_64k_cross_both_authorized_aliases(self):
        animal = await self.animal()
        blob = b"field note\n"*9000
        body = dict(resource_type="animal",resource_id=animal["id"],media_type="text/plain",
                    content_base64=base64.b64encode(blob).decode())
        r = await self.client.post(self.path("attachments"),headers=self.headers(),json=body)
        self.assertEqual(r.status_code,201,r.text[:300])
        download = "/v1/livestock/attachments/"+r.json()["id"]
        result = await self.client.get(download,params={"farm_id":self.farm})
        self.assertEqual(result.content,blob)
        self.assertIn("attachment",result.headers["content-disposition"])
        self.assertIn("no-store",result.headers["cache-control"])
        self.assertEqual(result.headers["x-content-sha256"],hashlib.sha256(blob).hexdigest())
        await self.login("other")
        self.assertEqual((await self.client.get(download,params={"farm_id":self.other["farm_id"]})).status_code,404)

    async def test_adapter_outage_does_not_change_required_readiness(self):
        def unusable(req):
            raise httpx.ConnectError("unavailable",request=req)
        app = create_app(access_url="http://access.test",herd_url="http://herd.test",operations_url="http://ops.test",
                         adapter_url="http://adapter.test",allow_insecure_local=True,public_origin=ORIGIN,
                         transports={"access":httpx.ASGITransport(app=self.access),"herd":httpx.ASGITransport(app=self.herd),
                                     "operations":httpx.ASGITransport(app=self.operations),"adapter":httpx.MockTransport(unusable)})
        async with httpx.AsyncClient(base_url=ORIGIN,transport=httpx.ASGITransport(app=app),cookies=self.client.cookies) as client:
            self.assertEqual((await client.get("/health/ready")).status_code,200)
            result = await client.get("/v1/livestock/sahool/context",params={"farm_id":self.farm})
            self.assertEqual(result.status_code,503)
            self.assertEqual(result.json()["error"]["correlation_id"],result.headers["x-correlation-id"])

    async def test_old_queued_identity_cannot_execute_with_changed_shared_farm_session(self):
        path=self.path("animals")
        payload={"tag":"scope-change-1","species":"sheep","sex":"unknown","breed":None,
                 "birth":{"mode":"unknown"},"dam_id":None,"sire_id":None}
        # Current owner token and CSRF are valid, but the queued actor/tenant are stale.
        for guard in ({"X-Operation-Actor":self.viewer["actor_id"],"X-Operation-Tenant":self.owner["tenant_id"]},
                      {"X-Operation-Actor":self.owner["actor_id"]},
                      {"X-Operation-Actor":self.owner["actor_id"],"X-Operation-Tenant":self.other["tenant_id"]}):
            r=await self.client.post(path,json=payload,headers=dict(self.headers(),**guard))
            self.assertEqual(r.status_code,403,r.text)
            self.assertEqual(r.json()["error"]["code"],"OPERATION_SCOPE_CHANGED")
        self.assertEqual((await self.client.get(path)).json()["items"],[])
        matching={"X-Operation-Actor":self.owner["actor_id"],"X-Operation-Tenant":self.owner["tenant_id"]}
        self.assertEqual((await self.client.post(path,json=payload,headers=dict(self.headers(),**matching))).status_code,201)

    async def test_untrusted_upstream_body_redirect_cookie_and_correlation_boundaries(self):
        correlation=str(uuid4())
        captured=[]
        async def service(req):
            captured.append(dict(req.headers))
            if req.url.path.endswith("/map"):
                return httpx.Response(200,headers={"Content-Type":"text/html","Set-Cookie":"bad=1"},content=b"<html>")
            if req.url.path.endswith("/alerts"):
                return httpx.Response(302,headers={"Location":"https://external.invalid"})
            if req.url.path.endswith("/devices"):
                return httpx.Response(200,json={"items":[]},headers={"Set-Cookie":"bad=1"})
            return httpx.Response(200,headers={"Content-Type":"application/json"},content=b" "*(2_000_001))
        app=create_app(access_url="http://access.test",herd_url="http://herd.test",operations_url="http://ops.test",
                       public_origin=ORIGIN,allow_insecure_local=True,tracking_url="http://tracking.test",
                       transports={"tracking":httpx.MockTransport(service)})
        async with httpx.AsyncClient(base_url=ORIGIN,transport=httpx.ASGITransport(app=app),cookies=self.client.cookies) as client:
            for path,status in (("map",503),("alerts",503),("telemetry",503),("devices",200)):
                r=await client.get("/v1/livestock/"+path,params={"farm_id":self.farm},
                                   headers={"X-Correlation-ID":correlation,"X-Tenant-ID":"other","Authorization":"Bearer forged"})
                self.assertEqual(r.status_code,status,r.text[:200])
                self.assertNotIn("set-cookie",r.headers)
                self.assertNotIn("location",r.headers)
                self.assertEqual(r.headers["x-correlation-id"],correlation)
            self.assertTrue(all(h["x-correlation-id"]==correlation and h["authorization"]!="Bearer forged" and
                                "x-tenant-id" not in h for h in captured))
        with self.assertRaises(ValueError):
            create_app(access_url="https://credentials:password@elsewhere.test",herd_url="http://herd.test",
                       operations_url="http://ops.test",public_origin=ORIGIN,allow_insecure_local=True)

    async def test_early_origin_rejection_has_its_trace_and_cache_protection(self):
        correlation=str(uuid4())
        r=await self.client.post("/api/login",headers={"Origin":"http://wrong.invalid","X-Correlation-ID":correlation},
                                 json={"username":"unused","password":"unused"})
        self.assertEqual(r.status_code,403)
        self.assertEqual(r.json()["error"].get("correlation_id"),correlation)
        self.assertIn("no-store",r.headers.get("cache-control",""))

    async def test_service_worker_has_root_scope_and_fixed_javascript_content(self):
        from unittest.mock import patch
        from services.web import app as web
        origin=self.root/"assets"
        origin.mkdir()
        (origin/"sw.js").write_text("self.addEventListener('install',()=>{});")
        with patch.object(web,"STATIC",origin):
            r=await self.client.get("/sw.js")
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers["service-worker-allowed"],"/")
        self.assertIn("javascript",r.headers["content-type"])

    async def test_vaccination_reconciles_real_core_record_and_valued_material_once(self):
        def command(path,body):
            return self.client.post(self.path(path),headers=self.headers(),json=body)
        animal=await self.animal()
        stamp="2026-01-03T08:00:00Z"
        receipt=await command("material-lots",{"kind":"medication","product":"field product reference","batch_ref":"B-04",
            "supplier_ref":"delivery-8","source":"signed receipt","received_at":"2026-01-01T00:00:00Z","quantity":"10",
            "unit":"mL","location":"A","total_cost":"1.01","currency":"SAR","reorder_at":"7"})
        self.assertEqual(receipt.status_code,201,receipt.text)
        lot=receipt.json()["id"]
        record=await command("health/records",{"animal_id":animal["id"],"kind":"vaccination","occurred_at":stamp,
            "source":"recorded veterinary evidence","description":"field record","product":"field product reference",
            "product_lot_ref":lot,"quantity":"3","unit":"mL"})
        self.assertEqual(record.status_code,201,record.text)
        pending=await command("material-reconciliations",{"lot_id":lot,"administration_id":record.json()["id"],
                              "from_location":"A","reason":"reconcile signed record"})
        self.assertEqual(pending.status_code,201,pending.text)
        result=await command("material-reconciliations/"+pending.json()["id"]+"/resolve",{"expected_version":1})
        self.assertEqual(result.status_code,201,result.text)
        self.assertEqual((result.json()["quantity"],result.json()["cost"]),("3","0.30"))
        financial=(await self.client.get(self.path("supply/outbox"))).json()["items"]
        self.assertEqual(sum(r["envelope"]["event_type"]=="material.movement_recorded" for r in financial),1)


class GatewayOIDCTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = oidc.OIDCFlowTests.asyncSetUp
    asyncTearDown = oidc.OIDCFlowTests.asyncTearDown
    module = oidc.OIDCFlowTests.module
    configured = oidc.OIDCFlowTests.configured

    async def test_prelogin_binding_and_fixed_redirect_with_real_access_session(self):
        origin = "http://127.0.0.1:8000"
        app = create_app(access_url="http://access.test",herd_url="http://herd.test",operations_url="http://ops.test",
                         public_origin=origin,allow_insecure_local=True,
                         transports={"access":httpx.ASGITransport(app=self.configured())})
        async with httpx.AsyncClient(base_url=origin,transport=httpx.ASGITransport(app=app)) as client:
            self.assertEqual((await client.get("/api/oidc/config")).json(),{"enabled":True})
            self.assertEqual((await client.post("/api/oidc/start",json={})).status_code,403)
            start = await client.post("/api/oidc/start",json={},headers={"Origin":origin})
            self.assertEqual(start.status_code,200,start.text)
            self.assertEqual(set(start.json()),{"authorization_url","expires_in"})
            self.assertIn("httponly",start.headers["set-cookie"].lower())
            self.assertIn("samesite=lax",start.headers["set-cookie"].lower())
            query = parse_qs(urlsplit(start.json()["authorization_url"]).query)
            self.nonce,self.challenge = query["nonce"][0],query["code_challenge"][0]
            args = {"state":query["state"][0],"code":"one-use-code"}
            other = httpx.AsyncClient(base_url=origin,transport=httpx.ASGITransport(app=app))
            async with other:
                rejected = await other.get("/api/oidc/callback",params=args)
                self.assertEqual(rejected.status_code,401)
                self.assertNotIn(args["code"],rejected.text)
            cb = await client.get("/api/oidc/callback",params=args)
            self.assertEqual((cb.status_code,cb.headers.get("location")),(303,"/"))
            self.assertNotIn("access_token",cb.text)
            self.assertEqual((await client.get("/api/session")).json()["user"]["id"],self.owner["actor_id"])
            invalid = await client.get("/api/oidc/callback",params=dict(args,next="https://arbitrary.invalid"))
            self.assertIn(invalid.status_code,{400,401,422})
            self.assertNotIn("location",invalid.headers)

"""Core ASGI behavior with real SQLite files and the v5 synthetic Access fixture."""
import base64
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

import httpx
from tests import test_herd as legacy
from services.herd.app import create_app

T0 = "2026-12-01T08:00:00Z"
T1 = "2026-12-02T08:00:00Z"
T2 = "2026-12-03T08:00:00Z"


class CoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "core.sqlite3"
        self.access = legacy.SyntheticAccess()
        self.app = create_app(self.path, self.access, clock=lambda: "2026-12-07T12:00:00Z")
        self.client = legacy.HerdEndpointTests.new_client(self.app)
        self.addAsyncCleanup(self.client.aclose)
        self.n = 0

    async def req(self, path, body=None, *, status=None, key=None, token=legacy.OWNER, farm=legacy.FARM_A):
        self.n += 1
        headers = legacy.HerdEndpointTests.headers(token, key or f"core-operation-{self.n}")
        url = f"/v1/farms/{farm}/{path}"
        res = await (self.client.get(url, headers=headers) if body is None else self.client.post(url, headers=headers, json=body))
        expected = status or (200 if body is None else 201)
        self.assertEqual(res.status_code, expected, (url, res.text))
        return res.json()

    def animal_body(self, species="goat", **changes):
        return dict(legacy.HerdEndpointTests.animal_body(None, species=species), **changes)

    async def group(self, name, count=0):
        return await self.req("groups", dict(name=name, species="goat", counted_headcount=count, effective_at=T0))

    async def test_optional_identity_all_species_and_identifier_history(self):
        for species in ("goat", "sheep", "cattle"):
            data = self.animal_body(species)
            del data["tag"]
            animal = await self.req("animals", data)
            self.assertIsNone(animal["tag"])
            self.assertEqual(animal["birth"], {"mode":"unknown"})
        path = f"animals/{animal['id']}"
        changed = await self.req(path + "/identifiers", dict(tag=" C-7 ", expected_version=1, reason="read tag"))
        self.assertEqual((changed["id"], changed["tag"], changed["version"]), (animal["id"], "C-7", 2))
        await self.req(path + "/identifiers", dict(tag=None, expected_version=1, reason="lost"), status=409)
        await self.req(path + "/identifiers", dict(tag=None, expected_version=2, reason="lost"))
        new = await self.req("animals", self.animal_body("cattle", tag="c-7"))
        self.assertNotEqual(new["id"], animal["id"])
        history = (await self.req(path + "/history"))["items"]
        self.assertEqual([i["event_type"] for i in history].count("identifier.changed"), 2)
        self.assertIn("C-7", str(history))

    async def test_correction_cycle_and_reverse_parent_validation(self):
        dam = await self.req("animals", self.animal_body(tag="DAM"))
        kid = await self.req("animals", self.animal_body(tag="KID", dam_id=dam["id"]))
        path = f"animals/{dam['id']}/corrections"
        for changes in ({"dam_id":kid["id"]},{"sex":"male"},{"species":"sheep"}):
            await self.req(path, dict(changes=changes, reason="field correction", expected_version=1), status=422)
        receipt = await self.req(path, dict(changes={"breed":"local"}, reason="verified", expected_version=1))
        self.assertEqual(receipt["breed"], "local")
        change = await self.req(f"animals/{dam['id']}/lifecycle", dict(expected_version=2, reason="record", effective_at=T0, purpose="fattening"))
        self.assertEqual(change["purpose"], "fattening")

    async def test_count_reconciliation_moves_history_totals_and_stale_version(self):
        a,b = await self.group("A", 2), await self.group("B")
        old = await self.req("headcount")
        r = await self.req(f"groups/{a['id']}/reconcile", dict(animals=[self.animal_body()], expected_version=1, effective_at=T1))
        kid = r["animals"][0]
        self.assertEqual((await self.req("headcount"))["total_headcount"],old["total_headcount"])
        move = dict(animal_id=kid["id"],expected_animal_version=kid["version"],from_group_id=a["id"],expected_source_version=2,expected_version=1,effective_at=T2)
        await self.req(f"groups/{b['id']}/moves",move)
        await self.req(f"groups/{b['id']}/moves",move,status=409)
        for group,when,counts in ((a,T1,(1,1)),(a,T2,(1,0)),(b,T2,(0,1))):
            snap = await self.req(f"groups/{group['id']}/snapshot?as_of={when}")
            self.assertEqual((snap["counted_headcount"],snap["identified_headcount"]),counts)
        self.assertEqual((await self.req("headcount"))["total_headcount"],2)
        incomplete = await self.group("missing",None)
        snap = await self.req(f"groups/{incomplete['id']}/snapshot")
        self.assertFalse(snap["complete"])
        self.assertIsNone(snap["total_headcount"])

    async def test_actual_birth_atomic_and_exact_retry(self):
        dam = await self.req("animals", self.animal_body(tag="DAM"))
        await self.req("reproduction",dict(animal_id=dam["id"],kind="pregnancy",description="recorded exam",source="exam",occurred_at=T0))
        self.assertEqual((await self.req("births"))["items"],[])
        birth = dict(dam_id=dam["id"],sire_id=None,offspring_count=2,occurred_at=T1,source="witness",offspring=[{"sex":"female","tag":None},{"sex":"male","tag":"K2"}])
        await self.req("births",dict(birth,offspring_count=3),status=422)
        await self.req("births",dict(birth,offspring=[birth["offspring"][0],dict(sex="female",tag="DAM")]),status=409)
        self.assertEqual(len((await self.req("animals"))["items"]),1)
        first = await self.req("births",birth,key="birth-key-0001")
        self.assertEqual(len(first["offspring"]),2)
        self.assertEqual(first,await self.req("births",birth,status=200,key="birth-key-0001"))
        self.assertEqual(len((await self.req("animals"))["items"]),3)
        self.assertEqual(len((await self.req("births"))["items"]),1)

    async def test_health_source_permissions_and_administration(self):
        a = await self.req("animals",self.animal_body(tag="H"))
        common = dict(animal_id=a["id"],source="field note",occurred_at=T0,description="entered by human")
        case = await self.req("health/records",dict(common,kind="case"))
        diagnosis = await self.req("health/records",dict(common,kind="diagnosis",case_id=case["id"]))
        self.assertEqual(diagnosis["recorded_by"],"actor-owner")
        plan = await self.req("health/records",dict(common,kind="treatment_plan",case_id=case["id"],product="P"))
        self.assertNotIn("administration", [i["kind"] for i in (await self.req("health/records"))["items"]])
        actual = dict(common,kind="administration",plan_id=plan["id"],product="P",market="M")
        admin = await self.req("health/records",actual)
        self.assertEqual(admin["withdrawal_status"],"undetermined")
        policy = await self.req("health/withdrawal-policies",dict(species="sheep",product="P",market="M",version_label="V1",source="ref",qualified_by="authority",effective_at=T0,reference="REF-1"))
        await self.req("health/records",dict(actual,policy_id=policy["id"]),status=422)
        await self.req("health/records",actual,status=403,token=legacy.VIEWER)
        await self.req("health/records",dict(common,kind="diagnosis"),status=404,token=legacy.TENANT_B)
        self.assertIn((legacy.OWNER,legacy.FARM_A,"health.write"),self.access.calls)

    async def test_milk_levels_disposition_no_combined_volume_or_revenue(self):
        a = await self.req("animals",self.animal_body(tag="M"))
        observation = dict(level="individual",subject_id=a["id"],quantity="8.50",unit="L",interval_start=T0,interval_end=T1,source="record",disposition="produced",calibration_ref=None)
        first = await self.req("milk/observations",observation,key="milk-op-0001")
        self.assertEqual(await self.req("milk/observations",observation,status=200,key="milk-op-0001"),first)
        await self.req("milk/observations",dict(observation,level="tank",subject_id="T",unit="kg",disposition="calf_internal"))
        listing = await self.req("milk/observations")
        self.assertEqual([i["quantity"] for i in listing["items"]],["8.50","8.50"])
        self.assertEqual({i["measurement_status"] for i in listing["items"]},{"unknown_calibration"})
        self.assertNotIn("revenue",str(listing))
        self.assertNotIn("total_quantity",listing)

    async def test_grazing_assignment_and_task_execution_are_distinct(self):
        grp = await self.group("A")
        plan = await self.req("grazing/plans",dict(group_id=grp["id"],pasture="north",starts_at=T0,ends_at=T2,source="manager"))
        self.assertEqual(plan["assessment"],"undetermined")
        self.assertEqual((await self.req("grazing/assignments"))["items"],[])
        data = dict(plan_id=plan["id"],effective_at=T0,ends_at=T2,source="actual record")
        await self.req("grazing/assignments",data)
        await self.req("grazing/assignments",data,status=409)
        task = await self.req("tasks",dict(title="inspect",due_at=T1,source="manager",plan_id=plan["id"]))
        path = f"tasks/{task['id']}/executions"
        self.assertEqual((await self.req(path))["items"],[])
        await self.req(path,dict(occurred_at=T1,outcome="completed",source="worker",note="observed"))
        self.assertEqual(len((await self.req(path))["items"]),1)

    async def test_attachment_scope_replay_and_restored_file(self):
        animal = await self.req("animals",self.animal_body(tag="X"))
        data = dict(resource_type="animal",resource_id=animal["id"],media_type="text/plain",content_base64=base64.b64encode(b"field note").decode())
        receipt = await self.req("attachments",data,key="attachment-op-01")
        self.assertEqual(receipt,await self.req("attachments",data,key="attachment-op-01",status=200))
        url = f"/v1/farms/farm-a/attachments/{receipt['id']}"
        res = await self.client.get(url,headers=legacy.HerdEndpointTests.headers())
        self.assertEqual(res.content,b"field note")
        self.assertEqual(res.headers["x-content-type-options"],"nosniff")
        for farm,token in (("farm-b",legacy.OWNER),("farm-a",legacy.TENANT_B)):
            await self.req("attachments/"+receipt["id"],farm=farm,token=token,status=404)
        restored = self.root / "restore"
        restored.mkdir()
        with closing(sqlite3.connect(self.path)) as src, closing(sqlite3.connect(restored/"copy.db")) as dst:
            src.backup(dst)
        shutil.copytree(self.app.state.attachment_dir,restored/"files")
        fresh = create_app(restored/"copy.db",self.access,attachment_dir=restored/"files")
        async with legacy.HerdEndpointTests.new_client(fresh) as client:
            self.assertEqual((await client.get(url,headers=legacy.HerdEndpointTests.headers())).content,b"field note")

    async def test_batch_is_independent_and_replay_rechecks_authorization(self):
        ops = [{"operation_id":"group-op-0001","kind":"groups","payload":{"name":"A","species":"goat","counted_headcount":0,"effective_at":T0}},{"operation_id":"invalid-op-0002","kind":"groups","payload":{}}]
        one = await self.req("events:batch",{"operations":ops},status=200)
        self.assertEqual([i["status"] for i in one["results"]],["accepted","rejected"])
        self.assertEqual([i["operation_id"] for i in one["results"]],[i["operation_id"] for i in ops])
        ops[0]["payload"]["name"]="B"
        two = await self.req("events:batch",{"operations":ops},status=200)
        self.assertEqual(two["results"][0]["status"],"conflict")
        self.assertEqual(len((await self.req("groups"))["items"]),1)

    async def test_outbox_failure_rolls_back_attachment_bytes_and_metadata(self):
        a = await self.req("animals",self.animal_body(tag="X"))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TRIGGER fail_event BEFORE INSERT ON domain_outbox BEGIN SELECT RAISE(ABORT,'fault'); END")
        body = dict(resource_type="animal",resource_id=a["id"],media_type="text/plain",content_base64="dGVzdA==")
        await self.req("attachments",body,status=500)
        self.assertEqual(list(self.app.state.attachment_dir.iterdir()),[])

    async def test_explicit_migration_preserves_true_v5_schema_and_facts(self):
        from services.herd.migration import migrate_v1_to_v2
        path = self.root/"v5.db"
        old = Path(__file__).parents[1]/"services/herd/schema_v1.sql"
        with closing(sqlite3.connect(path)) as con:
            con.executescript(old.read_text())
            con.execute("INSERT INTO animals VALUES ('a','t','f','A','a','goat','female',NULL,?,NULL,NULL,?,?,1)",('{"mode":"unknown"}',T0,"actor"))
            con.execute("INSERT INTO weights VALUES ('w','t','f','a','1','kg','1',?,'scale','note',?,'actor',1)",(T0,T0))
            con.commit()
        with self.assertRaises((ValueError,RuntimeError,sqlite3.DatabaseError)):
            create_app(path,self.access)
        migrate_v1_to_v2(path)
        migrate_v1_to_v2(path)
        with closing(sqlite3.connect(path)) as con:
            self.assertEqual(con.execute("SELECT tag,birth_json FROM animals").fetchall(),[('A','{"mode":"unknown"}')])
            self.assertEqual(con.execute("SELECT original_quantity FROM weights").fetchone()[0],"1")
            self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(),[])
        async with legacy.HerdEndpointTests.new_client(create_app(path,self.access)) as client:
            self.assertEqual((await client.get("/health/ready")).status_code,200)

    async def test_safe_binary_attachment_limit_invalid_type_and_integrity(self):
        import io
        import wave
        a = await self.req("animals",self.animal_body())
        with io.BytesIO() as raw:
            with wave.open(raw,"wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(1)
                wav.setframerate(8000)
                wav.writeframes(bytes(70100))
            data = raw.getvalue()
        body = dict(resource_type="animal",resource_id=a["id"],media_type="audio/wav",
                    content_base64=base64.b64encode(data).decode())
        receipt = await self.req("attachments",body)
        self.assertEqual(receipt["size_bytes"],len(data))
        await self.req("attachments",dict(body,content_base64="dGVzdA=="),status=422)
        await self.req("attachments",dict(body,media_type="text/html"),status=422)
        await self.req("attachments",dict(body,content_base64="!!!bad"),status=422)
        corrupted = self.app.state.attachment_dir / receipt["id"]
        corrupted.write_bytes(b"tamper")
        await self.req("attachments/"+receipt["id"],status=503)

    async def test_outbox_failure_in_batch_retains_other_results_and_stable_ids(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("CREATE TRIGGER selective_fault BEFORE INSERT ON herd_audit WHEN NEW.event_type='group.created' "
                         "BEGIN SELECT RAISE(ABORT,'test fault'); END")
        body = {"operations":[
            {"operation_id":"batch-valid-01","kind":"animals","payload":self.animal_body(tag="healthy")},
            {"operation_id":"batch-failed-02","kind":"groups","payload":{"name":"A","species":"goat","counted_headcount":2,"effective_at":T0}},
            {"operation_id":"batch-valid-03","kind":"animals","payload":self.animal_body(tag="healthy2")}]}
        res = await self.req("events:batch",body,status=200)
        self.assertEqual([x["status"] for x in res["results"]],["accepted","rejected","accepted"])
        self.assertTrue(res["results"][1]["error"]["retryable"])
        self.assertEqual(len((await self.req("animals"))["items"]),2)
        self.assertEqual((await self.req("groups"))["items"],[])
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("DROP TRIGGER selective_fault")
        res = await self.req("events:batch",body,status=200)
        self.assertEqual([x["replay"] for x in res["results"]],[True,False,True])

    async def test_simultaneous_versioned_identifier_edit_has_one_winner(self):
        import asyncio
        import threading
        animal = await self.req("animals",self.animal_body())
        url = f"/v1/farms/farm-a/animals/{animal['id']}/identifiers"
        barrier = threading.Barrier(2)
        def worker(tag):
            async def submit():
                async with legacy.HerdEndpointTests.new_client(self.app) as client:
                    return await client.post(url,headers=legacy.HerdEndpointTests.headers(key=f"operation-{tag}"),
                        json={"tag":tag,"expected_version":1,"reason":"read tag"})
            barrier.wait(timeout=5)
            return asyncio.run(submit())
        results = await asyncio.gather(*(asyncio.to_thread(worker,t) for t in ("a","b")))
        self.assertEqual(sorted(r.status_code for r in results),[201,409])
        current = await self.req("animals/"+animal["id"])
        self.assertEqual(current["version"],2)

    async def test_incompatible_milk_units_are_explicit_and_never_converted(self):
        body = dict(level="tank",subject_id="T",interval_start=T0,interval_end=T1,quantity="14.50",unit="L",
                    source="ticket",disposition="delivered",calibration_ref="CAL")
        await self.req("milk/observations",body)
        other = await self.req("milk/observations",dict(body,unit="kg",quantity="12.000"))
        self.assertEqual(other["comparison_status"],"incompatible_units")
        self.assertEqual(other["quantity"],"12.000")

    async def test_future_or_invalid_snapshot_as_of_and_pagination(self):
        g = await self.group("A")
        for t in ("tomorrow","2030-01-01T10:00:00Z"):
            await self.req(f"groups/{g['id']}/snapshot?as_of={t}",status=422)
        await self.req("groups?limit=101",status=422)
        await self.req("health/records?offset=-1",status=422)
        await self.req(f"groups/{g['id']}/snapshot",token=legacy.TENANT_B,status=404)

    async def test_pedigree_estimate_bound_conflict_rejected(self):
        dam = await self.req("animals",self.animal_body(birth={"mode":"estimated","as_of":"2026-12-01",
             "minimum_days":1,"maximum_days":10,"source":"inspection"}))
        await self.req("animals",self.animal_body(dam_id=dam["id"],birth={"mode":"known","date":"2020-01-01"}),status=422)

    async def test_malformed_offline_item_preserves_sibling_operation(self):
        operations = [{"kind":"groups","operation_id":"bad-shape-0001","payload":"invalid"},
                      {"kind":"animals","operation_id":"good-shape-0002","payload":self.animal_body()}]
        batch = await self.req("events:batch",{"operations":operations},status=200)
        self.assertEqual([(i["operation_id"],i["status"]) for i in batch["results"]],
                         [("bad-shape-0001","rejected"),("good-shape-0002","accepted")])

    async def test_sample_total_is_distinct_from_individual_and_historical_count(self):
        g = await self.group("A",3)
        path = f"groups/{g['id']}/sample-weights"
        sample = dict(sample_size=2,quantity="3000",unit="g",observed_at=T1,method="scale",source="notebook")
        saved = await self.req(path,sample)
        self.assertEqual((saved["sample_size"],saved["quantity_kg"],saved["group_headcount"]),(2,"3",3))
        self.assertEqual(saved["measurement_level"],"sample_total")
        self.assertNotIn("individual_weights",saved)
        self.assertEqual((await self.req(path))["items"],[saved])
        await self.req(path,dict(sample,sample_size=4),status=422)
        self.assertEqual((await self.req("animals"))["items"],[])

    async def test_growth_uses_real_interval_exact_rational_and_method(self):
        a = await self.req("animals",self.animal_body())
        weights = f"animals/{a['id']}/weights"
        data = dict(quantity="1000.000",unit="g",observed_at=T0,method="scale",source="operator",measurement_basis="measured")
        first = await self.req(weights,data)
        second = await self.req(weights,dict(data,quantity="2500.000",observed_at=T2))
        path = f"animals/{a['id']}/growth?first_weight_id={first['id']}&last_weight_id="
        result = await self.req(path+second["id"])
        self.assertEqual(result["gain_kg"],"1.5")
        self.assertEqual(result["kg_per_day"],{"numerator":"3","denominator":"4"})
        self.assertEqual((await self.req(path+first["id"]))["status"],"undetermined")
        other = await self.req(weights,dict(data,method="estimate",observed_at=T1))
        self.assertEqual((await self.req(path+other["id"]))["reason"],"measurement_methods_differ")
        await self.req(path+second["id"],token=legacy.TENANT_B,status=404)

    async def test_milk_lactation_quality_links_and_closure(self):
        dam = await self.req("animals",self.animal_body())
        birth = await self.req("births",dict(dam_id=dam["id"],sire_id=None,offspring_count=1,
            offspring=[{"sex":"male"}],occurred_at=T0,source="birth record"))
        data = dict(animal_id=dam["id"],birth_id=birth["id"],started_at=T0,source="worker")
        cycle = await self.req("milk/lactations",data)
        await self.req("milk/lactations",data,status=409)
        child = birth["offspring"][0]["id"]
        await self.req("milk/lactations",dict(data,animal_id=child),status=422)
        milk = await self.req("milk/observations",dict(level="individual",subject_id=dam["id"],quantity="2.4",unit="L",
            interval_start=T0,interval_end=T1,source="scale",disposition="produced",lactation_id=cycle["id"]))
        quality = dict(observation_id=milk["id"],sample_ref="S-01",laboratory="lab A",analyte="fat",
                       quantity="4.20",unit="%",observed_at=T1,source="lab report")
        result = await self.req("milk/quality",quality)
        self.assertEqual(result["quantity"],"4.20")
        self.assertNotIn("diagnosis",result)
        self.assertEqual((await self.req("milk/quality"))["items"],[result])
        close = f"milk/lactations/{cycle['id']}/end"
        await self.req(close,dict(ended_at=T0,expected_version=1,source="records"),status=422)
        await self.req(close,dict(ended_at=T2,expected_version=1,source="records"))
        current = (await self.req("milk/lactations"))["items"][0]
        self.assertEqual((current["state"],current["version"]),("closed",2))

    async def test_boundary_versions_reject_crossings_and_bind_grazing_to_specific_shape(self):
        ring = [["40","20"],["41","20"],["41","21"],["40","21"],["40","20"]]
        group = await self.group("A")
        create = dict(name="North",effective_at=T0,source="survey",ring=ring)
        area = await self.req("boundaries",create)
        gid = area["boundary_id"]
        updated = [["40","20"],["42","20"],["42","21"],["40","21"],["40","20"]]
        path = f"boundaries/{gid}/versions"
        revision = dict(expected_version=1,effective_at=T1,source="second survey",reason="new fence",ring=updated)
        receipt = await self.req(path,revision)
        self.assertEqual((receipt["version"],receipt["boundary_id"]),(2,gid))
        await self.req(path,revision,status=409)
        self.assertEqual([(i["version"],i["ring"]) for i in (await self.req(path))["items"]],[(1,ring),(2,updated)])
        plan = dict(group_id=group["id"],pasture="north",starts_at=T0,ends_at=T1,source="manager",
                    boundary_id=gid,boundary_version=1)
        self.assertEqual((await self.req("grazing/plans",plan))["boundary_version"],1)
        await self.req("grazing/plans",dict(plan,boundary_version=2),status=422)
        await self.req("boundaries",dict(create,ring=[ring[0],ring[2],ring[1],ring[3],ring[0]]),status=422)
        await self.req(path,token=legacy.TENANT_B,status=404)

    async def test_withdrawal_decision_binds_actual_record_human_qualification_and_policy(self):
        a = await self.req("animals",self.animal_body())
        base = dict(animal_id=a["id"],occurred_at=T0,source="signed record",description="recorded",product="P",market="M")
        plan = await self.req("health/records",dict(base,kind="treatment_plan"))
        actual = await self.req("health/records",dict(base,kind="administration",plan_id=plan["id"]))
        self.assertEqual(await self.req("health/records/"+actual["id"]),actual)
        policy = dict(species="goat",product="P",market="M",version_label="1",qualified_by="authority",
                      reference="doc",source="qualified source",effective_at=T0,duration="2",duration_unit="days")
        await self.req("health/withdrawal-policies",dict(policy,duration_unit=None),status=422)
        ref = await self.req("health/withdrawal-policies",policy)
        decision = dict(administration_id=plan["id"],expected_version=1,policy_id=ref["id"],decision="released",reviewed_at=T2,
                        reason="signed human determination",reference="signed-record-1",reviewer_qualification_ref="Q-1",source="qualified reviewer")
        await self.req("health/withdrawal-decisions",decision,status=422)
        await self.req("health/withdrawal-decisions",dict(decision,administration_id=actual["id"],policy_id=None),status=422)
        saved = await self.req("health/withdrawal-decisions",dict(decision,administration_id=actual["id"]))
        self.assertEqual((saved["version"],saved["recorded_by"],saved["decision"]),(2,"actor-owner","released"))
        self.assertEqual((await self.req("health/records/"+actual["id"]))["withdrawal_status"],"undetermined")
        await self.req("health/records/"+actual["id"],token=legacy.TENANT_B,status=404)

    async def test_clinical_lab_followup_quarantine_and_vaccination_are_distinct(self):
        a = await self.req("animals",self.animal_body())
        base = dict(animal_id=a["id"],occurred_at=T0,source="clinic",description="record")
        exam = await self.req("health/records",dict(base,kind="exam"))
        lab = dict(base,kind="lab_result",sample_ref="S-1",laboratory="lab",analyte="reported marker",result_text="reported as observed")
        await self.req("health/records",dict(lab,sample_ref=None),status=422)
        result = await self.req("health/records",lab)
        await self.req("health/records",dict(base,kind="follow_up",related_record_id=result["id"]))
        prevention = await self.req("health/records",dict(base,kind="prevention_plan",product="V"))
        await self.req("health/records",dict(base,kind="vaccination",plan_id=prevention["id"],product="V"))
        start = await self.req("health/records",dict(base,kind="quarantine",quarantine_action="start"))
        await self.req("health/records",dict(base,kind="quarantine",quarantine_action="end",related_record_id=exam["id"],occurred_at=T1),status=422)
        await self.req("health/records",dict(base,kind="quarantine",quarantine_action="end",related_record_id=start["id"],occurred_at=T1))
        self.assertNotIn("diagnosis",[r["kind"] for r in (await self.req("health/records"))["items"]])

    async def test_facilities_housing_and_water_keep_unknowns_and_conflicting_assignments(self):
        a = await self.req("animals",self.animal_body())
        g = await self.group("unobserved",None)
        body = dict(kind="housing",name="barn A",capacity_headcount=2,effective_at=T0,source="survey")
        barn = await self.req("facilities",body)
        facility_id = barn["facility_id"]
        other = await self.req("facilities",dict(body,name="barn B"))
        path = f"facilities/{facility_id}/versions"
        revision = dict(expected_version=1,name="main barn",capacity_headcount=3,effective_at=T2,reason="new area",source="survey")
        await self.req(path,revision)
        self.assertEqual([x["capacity_headcount"] for x in (await self.req(path))["items"]],[2,3])
        occupancy = dict(facility_id=facility_id,facility_version=1,subject_type="individual",subject_id=a["id"],
                         starts_at=T0,ends_at=None,source="entry",observed_headcount=None)
        occ = await self.req("housing/occupancies",occupancy)
        self.assertEqual(occ["assigned_headcount"],1)
        await self.req("housing/occupancies",dict(occupancy,facility_id=other["id"]),status=409)
        await self.req(f"housing/occupancies/{occ['id']}/end",dict(ended_at=T1,expected_version=1,source="exit"))
        await self.req("housing/occupancies",dict(occupancy,facility_id=other["id"],starts_at=T1))
        unknown = await self.req("housing/occupancies",dict(occupancy,subject_type="group",subject_id=g["id"]))
        self.assertIsNone(unknown["assigned_headcount"])
        water = await self.req("facilities",dict(body,kind="water",name="trough",capacity_headcount=None))
        observation = dict(facility_id=water["id"],facility_version=1,group_id=g["id"],observed_at=T1,kind="inspection",
                           quantity=None,unit=None,observed_headcount=None,source="field notebook",note="inspection performed")
        sample = await self.req("watering/observations",observation)
        self.assertIsNone(sample["quantity"])
        self.assertIsNone(sample["observed_headcount"])
        await self.req("watering/observations",dict(observation,quantity="4",unit=None),status=422)
        await self.req("watering/observations",dict(observation,quantity="0",unit="L",kind="water_provided"))
        self.assertEqual(len((await self.req("watering/observations"))["items"]),2)

    async def test_grazing_contract_limits_planning_and_actual_assignment(self):
        g = await self.group("A",3)
        body = dict(group_id=g["id"],pasture="north",counterparty="Cooperative A",reference="GC-1",starts_at=T0,ends_at=T2,
                    contracted_headcount=None,source="signed record")
        contract = await self.req("grazing/contracts",body)
        plan = {k:body[k] for k in ("group_id","pasture","starts_at","ends_at","source")}
        await self.req("grazing/plans",dict(plan,contract_id=contract["id"],pasture="south"),status=422)
        accepted = await self.req("grazing/plans",dict(plan,contract_id=contract["id"]))
        assignment = await self.req("grazing/assignments",dict(plan_id=accepted["id"],effective_at=T0,ends_at=T1,
                                    source="observed assignment",observed_headcount=2,before_note="field note"))
        self.assertEqual(assignment["contract_id"],contract["id"])
        self.assertEqual(assignment["observed_headcount"],2)

    async def test_unclassified_and_estimated_weights_never_become_measured_growth(self):
        a = await self.req("animals",self.animal_body())
        url = f"animals/{a['id']}/weights"
        prior = dict(quantity="12.0",unit="kg",observed_at=T0,method="visual record",source="notebook")
        first = await self.req(url,prior)
        other = await self.req(url,dict(prior,quantity="14.0",observed_at=T1))
        compare = f"animals/{a['id']}/growth?first_weight_id={first['id']}&last_weight_id={other['id']}"
        self.assertEqual((await self.req(compare))["reason"],"measurement_basis_unknown")
        estimates=[]
        for t in (T0,T1):
            estimates.append(await self.req(url,dict(prior,observed_at=t,measurement_basis="estimated",purpose="weaning",
                                                      calibration_ref="study-ref")))
        compared = await self.req(f"animals/{a['id']}/growth?first_weight_id={estimates[0]['id']}&last_weight_id={estimates[1]['id']}")
        self.assertEqual(compared["reason"],"estimated_weights")
        self.assertIsNone(compared["gain_kg"])
        saved = (await self.req(url))["items"]
        self.assertEqual(sum(r.get("measurement_basis")=="estimated" and r.get("purpose")=="weaning" for r in saved),2)

    async def test_existing_v2_drift_fails_closed_at_startup(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("DROP TRIGGER core_facts_no_delete")
        with self.assertRaises((ValueError,RuntimeError,sqlite3.DatabaseError)):
            create_app(self.path,self.access)

    async def test_collaborator_only_receives_active_scoped_grants_and_cannot_replay_after_revocation(self):
        from common.api import DomainError
        from common.auth import Principal
        from uuid import uuid4

        collaborator = str(uuid4())
        token = "collaborator-test-token-1234567"
        authority = self.access.authorize
        async def authorize(bearer, farm, permission):
            if bearer == token:
                if permission not in {"shared.read","shared.execute"}:
                    raise DomainError(403,"PERMISSION_DENIED","Not permitted")
                return Principal(collaborator,"tenant-a",farm,"collaborator")
            return await authority(bearer,farm,permission)
        async def member(method,path,*,token=None,body=None):
            self.assertEqual((method,token),("GET",legacy.OWNER))
            if path != f"/v1/farms/farm-a/members/{collaborator}":
                raise DomainError(404,"MEMBER_NOT_FOUND","No such member")
            return {"id":collaborator,"role":"collaborator"}
        self.access.authorize = authorize
        self.access.request = member
        animal = await self.req("animals",self.animal_body())
        task = await self.req("tasks",dict(title="field visit",due_at=T2,source="private plan"))
        other = await self.req("tasks",dict(title="unshared task",due_at=T2,source="private"))
        grant = dict(grantee_id=collaborator,resource_type="animal",resource_id=animal["id"],can_execute=False,
                     valid_from=T0,valid_until="2027-01-01T10:00:00Z",source="membership agreement")
        await self.req("sharing/grants",dict(grant,grantee_id=str(uuid4())),status=404)
        await self.req("sharing/grants",dict(grant,can_execute=True),status=422)
        receipt = await self.req("sharing/grants",grant)
        shared = (await self.req("shared/animals",token=token))["items"]
        self.assertEqual(set(shared[0]),{"id","farm_id","tag","species","sex","status","purpose","can_locate"})
        self.assertIs(shared[0]["can_locate"],False)
        self.assertEqual(shared[0]["id"],animal["id"])
        self.assertEqual((await self.req("shared/animals",farm="farm-b",token=token))["items"],[])
        await self.req("health/records",token=token,status=403)
        await self.req("sharing/grants",token=token,status=403)
        execution = dict(occurred_at=T2,outcome="completed",note="observed",source="worker")
        target = f"shared/tasks/{task['id']}/executions"
        await self.req(target,execution,token=token,status=404)
        await self.req("sharing/grants",dict(grant,resource_type="task",resource_id=task["id"],can_locate=True),status=422)
        second = await self.req("sharing/grants",dict(grant,resource_type="task",resource_id=task["id"],can_execute=True))
        self.assertEqual((await self.req("shared/tasks",token=token))["items"],[{
            "id":task["id"],"title":"field visit","due_at":T2,"can_execute":True}])
        await self.req(f"shared/tasks/{other['id']}/executions",execution,token=token,status=404)
        await self.req(target,execution,token=token,key="shared-work-operation")
        await self.req(f"sharing/grants/{second['id']}/revoke",dict(expected_version=1,reason="work finished"))
        await self.req(target,execution,token=token,key="shared-work-operation",status=404)
        self.assertEqual((await self.req("shared/tasks",token=token))["items"],[])
        self.assertEqual(len((await self.req(f"tasks/{task['id']}/executions"))["items"]),1)
        await self.req(f"sharing/grants/{receipt['id']}/revoke",dict(expected_version=1,reason="expired"))
        self.assertEqual((await self.req("shared/animals",token=token))["items"],[])
        await self.req("sharing/grants",dict(grant,can_locate=True))
        self.assertIs((await self.req("shared/animals",token=token))["items"][0]["can_locate"],True)

    async def test_dry_off_plan_never_closes_cycle_until_actual_end(self):
        dam = await self.req("animals",self.animal_body())
        cycle = await self.req("milk/lactations",dict(animal_id=dam["id"],birth_id=None,started_at=T0,source="record"))
        path = f"milk/lactations/{cycle['id']}"
        plan = await self.req(path+"/dry-off-plans",dict(expected_version=1,planned_for="2026-12-10T08:00:00Z",
                                                        source="approved plan",reason="planned change"))
        self.assertEqual((await self.req(path+"/dry-off-plans"))["items"],[plan])
        reread = (await self.req("milk/lactations"))["items"][0]
        self.assertEqual((reread["state"],reread["ended_at"],reread["version"]),("open",None,1))
        actual = await self.req(path+"/end",dict(ended_at=T2,expected_version=1,source="observed actual",plan_id=plan["id"]))
        self.assertEqual((actual["plan_id"],actual["ended_at"]),(plan["id"],T2))

    async def test_milk_disposition_attaches_scoped_human_decision_and_keeps_unknown_by_default(self):
        a,b = await self.req("animals",self.animal_body()),await self.req("animals",self.animal_body())
        actual = await self.req("health/records",dict(animal_id=a["id"],kind="administration",occurred_at=T0,source="log",
                                    description="observed",product="P",market="M"))
        dec = await self.req("health/withdrawal-decisions",dict(administration_id=actual["id"],expected_version=1,policy_id=None,
                            decision="held",reviewed_at=T1,reason="review",reference="signed",reviewer_qualification_ref="Q",source="clinic"))
        observation = dict(level="individual",subject_id=a["id"],quantity="4.25",unit="L",interval_start=T0,interval_end=T1,
                           source="milking",disposition="excluded",disposition_reason="documented review")
        no_ref = await self.req("milk/observations",observation)
        self.assertEqual(no_ref["release_status"],"undetermined")
        linked = dict(observation,health_decision_id=dec["id"],disposition_at=T2)
        accepted = await self.req("milk/observations",linked)
        self.assertEqual(accepted["release_status"],"referenced_human_hold")
        await self.req("milk/observations",dict(linked,subject_id=b["id"]),status=422)
        await self.req("milk/observations",dict(linked,level="tank",subject_id="T1"),status=422)
        await self.req("milk/observations",dict(linked,disposition="delivered"),status=422)
        self.assertIn((legacy.OWNER,legacy.FARM_A,"health.read"),self.access.calls)

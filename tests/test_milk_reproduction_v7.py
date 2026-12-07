"""Source-bound milk quantity and reproduction journeys through real Core HTTP/SQLite."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from services.herd.app import create_app
from tests import test_herd as legacy

T0 = "2026-12-01T06:00:00Z"
T1 = "2026-12-01T07:00:00Z"
T2 = "2026-12-02T08:00:00Z"
T3 = "2026-12-03T08:00:00Z"


class MilkReproductionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "core.sqlite3"
        self.access = legacy.SyntheticAccess()
        self.app = create_app(self.path, self.access, clock=lambda: "2026-12-07T12:00:00Z")
        self.client = legacy.HerdEndpointTests.new_client(self.app)
        self.addAsyncCleanup(self.client.aclose)
        self.n = 0

    async def req(self, path, body=None, *, status=None, key=None, farm=legacy.FARM_A, token=legacy.OWNER):
        self.n += 1
        headers = legacy.HerdEndpointTests.headers(token, key or f"core-v7-operation-{self.n}")
        url = f"/v1/farms/{farm}/{path}"
        response = await (self.client.get(url, headers=headers) if body is None else
                          self.client.post(url, headers=headers, json=body))
        self.assertEqual(response.status_code, status or (200 if body is None else 201), response.text)
        return response.json()

    async def animal(self, species="goat", **fields):
        return await self.req("animals", legacy.HerdEndpointTests.animal_body(None, species=species, **fields))

    def session_body(self, **fields):
        return dict(session_ref="milking-log-1", level="tank", subject_id="tank-A", species="goat", activity="dairy",
                    quantity="12.50", unit="L", interval_start=T0, interval_end=T1, source="signed milking record", **fields)

    async def test_session_reconciliation_keeps_single_level_and_exact_source_units(self):
        for species in ("goat", "sheep", "cattle"):
            for level in ("individual", "group", "tank"):
                for unit in ("L", "kg"):
                    with self.subTest(species=species, level=level, unit=unit):
                        if level == "individual":
                            subject = (await self.animal(species))["id"]
                        elif level == "group":
                            subject = (await self.req("groups", dict(name="counted", species=species,
                                       counted_headcount=None, effective_at=T0)))["id"]
                        else:
                            subject = f"tank-{species}-{unit}"
                        body = self.session_body()
                        body.update(species=species, level=level, unit=unit, subject_id=subject,
                                    session_ref=f"source-{species}-{level}-{unit}")
                        session = await self.req("milk/sessions", body)
                        result = await self.req(f"milk/sessions/{session['id']}/reconciliation")
                        self.assertEqual(result["session"]["quantity"], "12.50")
                        self.assertEqual((result["produced_quantity"], result["accounted_quantity"], result["unaccounted_quantity"]),
                                         ("12.5", "0", "12.5"))
                        self.assertEqual(result["unit"], unit)
                        self.assertEqual(result["version"], 1)
                        self.assertFalse(result["complete"])
                        self.assertEqual(result["dispositions"], [])
                        self.assertEqual(result["cost_evidence_ref"]["session_id"], session["id"])
                        self.assertEqual(result["session"]["recorded_by"], "actor-owner")
        self.assertEqual(len((await self.req("milk/sessions"))["items"]), 18)

    async def test_session_duplicate_sources_overlap_replay_and_unknown_legacy_are_distinct(self):
        body = self.session_body()
        first = await self.req("milk/sessions", body, key="milk-session-stable-key")
        self.assertEqual(await self.req("milk/sessions", body, key="milk-session-stable-key", status=200), first)
        await self.req("milk/sessions", dict(body, quantity="13"), key="milk-session-stable-key", status=409)
        await self.req("milk/sessions", body, status=409)
        await self.req("milk/sessions", dict(body, session_ref="different-log", unit="kg"), status=409)
        await self.req("milk/sessions", dict(body, subject_id="tank-B"), status=409)
        await self.req("milk/observations", {k:v for k,v in dict(body, quantity="900", disposition="produced", activity="milk").items()
                                             if k != "session_ref"})
        result = await self.req(f"milk/sessions/{first['id']}/reconciliation")
        self.assertEqual(result["produced_quantity"], "12.5")
        self.assertEqual(result["legacy_observations"], "not_included")
        self.assertEqual(len((await self.req("milk/observations"))["items"]), 1)

    async def test_sessions_enforce_species_lifecycle_interval_and_scope(self):
        female = await self.animal()
        male = await self.animal(sex="male")
        body = dict(self.session_body(), level="individual", subject_id=female["id"])
        for changes in ({"species":"cattle"}, {"unit":"g"}, {"quantity":"-1"}, {"quantity":1.5},
                        {"interval_start":T1}, {"interval_end":"2027-01-01T00:00:00Z"},
                        {"subject_id":male["id"]}, {"activity":"milk"}, {"tenant_id":"forged"}):
            with self.subTest(changes=changes):
                await self.req("milk/sessions", dict(body, **changes), status=422)
        await self.req("milk/sessions", body, farm=legacy.FARM_B, status=404)
        await self.req("milk/sessions", body, token=legacy.TENANT_B, status=404)
        await self.req(f"animals/{female['id']}/lifecycle", dict(expected_version=1,status="sold",effective_at=T0,reason="sale"))
        await self.req("milk/sessions", body, status=422)

    async def test_session_replay_reauthorizes_and_read_has_no_cross_scope_rows(self):
        body = self.session_body()
        first = await self.req("milk/sessions", body, key="milk-live-authority")
        path = f"milk/sessions/{first['id']}/reconciliation"
        await self.req(path, farm=legacy.FARM_B, status=404)
        await self.req(path, token=legacy.TENANT_B, status=404)
        self.assertEqual((await self.req("milk/sessions", token=legacy.TENANT_B))["items"], [])
        await self.req("milk/sessions", body, token=legacy.VIEWER, status=403)
        self.access.invalid.add(legacy.OWNER)
        await self.req("milk/sessions", body, key="milk-live-authority", status=401)
        self.assertEqual(await self.req("milk/sessions", body, key="milk-live-authority", token=legacy.RENEWED, status=200), first)

    def disposition_body(self, **fields):
        return dict(dict(expected_version=1, disposition="excluded", quantity="2.5", unit="L", occurred_at=T2,
                         source="handling log", reference="disposition-1", reason="documented exclusion"), **fields)

    async def test_dispositions_conserve_quantities_and_each_record_is_counted_once(self):
        session = await self.req("milk/sessions", self.session_body())
        path = f"milk/sessions/{session['id']}"
        body = self.disposition_body()
        first = await self.req(path + "/dispositions", body, key="one-disposition-source")
        self.assertEqual(first["session_id"], session["id"])
        self.assertEqual(first["version"], 2)
        self.assertEqual(await self.req(path + "/dispositions", body, key="one-disposition-source", status=200), first)
        await self.req(path + "/dispositions", dict(body, expected_version=2), status=409)
        await self.req(path + "/dispositions", dict(body, reference="over", expected_version=2, quantity="10.000001"), status=422)
        await self.req(path + "/dispositions", dict(body, reference="stale"), status=409)
        internal = await self.req(path + "/dispositions", self.disposition_body(
            expected_version=2, disposition="calf_internal", quantity="3", reference="calf-log"))
        delivery = await self.req(path + "/dispositions", self.disposition_body(
            expected_version=3, disposition="delivered", quantity="7", reference="delivery-note"))
        await self.req(path + "/dispositions", self.disposition_body(
            expected_version=4, disposition="sold", quantity="7", reference="same-milk-sale"), status=422)
        result = await self.req(path + "/reconciliation")
        self.assertEqual((result["produced_quantity"], result["accounted_quantity"], result["unaccounted_quantity"]), ("12.5","12.5","0"))
        self.assertTrue(result["complete"])
        self.assertEqual(result["version"], 4)
        self.assertEqual({d["id"] for d in result["dispositions"]}, {first["id"],internal["id"],delivery["id"]})
        self.assertEqual({d["disposition"]:d["effective_quantity"] for d in result["dispositions"]},
                         {"excluded":"2.5","calf_internal":"3","delivered":"7"})
        self.assertEqual(set(result["cost_evidence_ref"]["disposition_ids"]), {first["id"],internal["id"],delivery["id"]})

    async def test_disposition_units_scope_time_positive_quantity_and_clinical_reference(self):
        animal = await self.animal()
        session = await self.req("milk/sessions", dict(self.session_body(), level="individual", subject_id=animal["id"]))
        path = f"milk/sessions/{session['id']}/dispositions"
        body = self.disposition_body()
        for fields in ({"unit":"kg"}, {"occurred_at":T0}, {"occurred_at":"2027-01-01T00:00:00Z"},
                       {"quantity":"0"}, {"reason":" "}, {"disposition":"produced"}, {"species":"cattle"}):
            with self.subTest(fields=fields):
                await self.req(path, dict(body, **fields), status=422)
        await self.req(path, body, farm=legacy.FARM_B, status=404)
        await self.req(path, body, token=legacy.TENANT_B, status=404)
        actual = await self.req("health/records", dict(animal_id=animal["id"], kind="administration", occurred_at=T0,
                               source="clinic", description="observed", product="P", market="M"))
        held = await self.req("health/withdrawal-decisions", dict(administration_id=actual["id"], expected_version=1,
                             policy_id=None, decision="held", reviewed_at=T1, reviewer_qualification_ref="Q",
                             reference="human-review", reason="documented hold", source="clinic"))
        await self.req(path, dict(body, disposition="sold", health_decision_id=held["id"]), status=422)
        accepted = await self.req(path, dict(body, health_decision_id=held["id"]))
        self.assertEqual(accepted["release_status"], "referenced_human_hold")
        self.assertIn((legacy.OWNER, legacy.FARM_A, "health.read"), self.access.calls)

    async def test_disposition_failure_rolls_back_fact_receipt_audit_and_outbox_together(self):
        session = await self.req("milk/sessions", self.session_body())
        path = f"milk/sessions/{session['id']}"
        with closing(sqlite3.connect(self.path)) as con:
            con.execute("CREATE TRIGGER test_fail_milk_outbox BEFORE INSERT ON domain_outbox BEGIN SELECT RAISE(ABORT,'controlled storage failure'); END")
        await self.req(path + "/dispositions", self.disposition_body(), key="rollback-disposition", status=500)
        result = await self.req(path + "/reconciliation")
        self.assertEqual((result["version"],result["accounted_quantity"]), (1,"0"))
        with closing(sqlite3.connect(self.path)) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM core_operation_ids WHERE operation_id='rollback-disposition'").fetchone()[0],0)
            self.assertEqual(con.execute("SELECT count(*) FROM herd_audit WHERE event_type='milk.disposition.recorded'").fetchone()[0],0)
            con.execute("DROP TRIGGER test_fail_milk_outbox")
        saved = await self.req(path + "/dispositions", self.disposition_body(), key="rollback-disposition")
        with closing(sqlite3.connect(self.path)) as con:
            envelope = json.loads(con.execute("SELECT envelope_json FROM domain_outbox WHERE envelope_json LIKE '%milk.disposition.recorded%'").fetchone()[0])
        self.assertEqual(envelope["payload"]["session_id"], session["id"])
        self.assertEqual(envelope["payload"]["disposition_id"], saved["id"])
        self.assertEqual(envelope["payload"]["session_version"], 2)

    def correction_body(self, session_id, **fields):
        return dict(dict(expected_version=2, target_type="production", target_id=session_id, quantity="10.5", unit="L",
                         corrected_at=T3, source="signed reconciliation", reference="correction-1", reason="meter transcription"), **fields)

    async def test_corrections_replace_effective_quantity_without_rewriting_original_evidence(self):
        session = await self.req("milk/sessions", self.session_body())
        path = f"milk/sessions/{session['id']}"
        disp = await self.req(path + "/dispositions", self.disposition_body())
        correction = self.correction_body(session["id"])
        production = await self.req(path + "/corrections", correction, key="milk-production-correction")
        self.assertEqual((production["previous_quantity"],production["quantity"]), ("12.5","10.5"))
        self.assertIsNone(production["previous_correction_id"])
        self.assertEqual(await self.req(path + "/corrections", correction, key="milk-production-correction", status=200), production)
        revised = await self.req(path + "/corrections", self.correction_body(session["id"], expected_version=3,
                                  target_type="disposition", target_id=disp["id"], quantity="1.25", reference="correction-2"))
        final = await self.req(path + "/corrections", self.correction_body(session["id"], expected_version=4,
                               target_type="disposition", target_id=disp["id"], quantity="0", reference="correction-3"))
        view = await self.req(path + "/reconciliation")
        self.assertEqual((view["produced_quantity"],view["accounted_quantity"],view["unaccounted_quantity"],view["version"]),
                         ("10.5","0","10.5",5))
        self.assertFalse(view["complete"])
        self.assertEqual(view["session"]["quantity"], "12.50")
        self.assertEqual(view["dispositions"][0]["quantity"], "2.5")
        self.assertEqual(view["dispositions"][0]["effective_quantity"], "0")
        self.assertEqual(view["dispositions"][0]["correction_ids"], [revised["id"],final["id"]])
        self.assertEqual(final["previous_correction_id"],revised["id"])
        self.assertEqual(view["cost_evidence_ref"]["correction_ids"], [production["id"],revised["id"],final["id"]])
        self.assertEqual(len(view["corrections"]), 3)
        with closing(sqlite3.connect(self.path)) as con:
            immutable = json.loads(con.execute("SELECT result_json FROM core_facts WHERE id=?",(disp["id"],)).fetchone()[0])
            self.assertEqual(immutable["quantity"], "2.5")
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE core_facts SET result_json='{}' WHERE id=?",(disp["id"],))

    async def test_corrections_reject_overallocation_stale_reference_unit_scope_and_late_time(self):
        session = await self.req("milk/sessions", self.session_body())
        path = f"milk/sessions/{session['id']}"
        disp = await self.req(path + "/dispositions", self.disposition_body())
        other = await self.req("milk/sessions", dict(self.session_body(),session_ref="other-source",subject_id="tank-B"))
        other_disp = await self.req(f"milk/sessions/{other['id']}/dispositions", self.disposition_body())
        base = self.correction_body(session["id"])
        for fields,code in (({"quantity":"2.49"},422), ({"unit":"kg"},422), ({"target_id":other["id"]},422),
                            ({"target_type":"disposition","target_id":other_disp["id"]},422),
                            ({"target_type":"disposition","target_id":disp["id"],"quantity":"12.500001"},422),
                            ({"expected_version":1},409), ({"corrected_at":T1},409), ({"quantity":"12.500"},409)):
            with self.subTest(fields=fields):
                await self.req(path + "/corrections",dict(base,**fields),status=code)
        await self.req(path + "/corrections",base,farm=legacy.FARM_B,status=404)
        await self.req(path + "/corrections",base,token=legacy.TENANT_B,status=404)
        await self.req(path + "/corrections",base)
        await self.req(path + "/corrections",dict(base,expected_version=3,quantity="10"),status=409)
        await self.req(path + "/dispositions",self.disposition_body(expected_version=3,reference="late-event"),status=409)
        view = await self.req(path + "/reconciliation")
        self.assertEqual((view["version"],view["produced_quantity"],len(view["corrections"])), (3,"10.5",1))

    async def test_concurrent_dispositions_with_same_version_have_one_winner(self):
        import asyncio
        session = await self.req("milk/sessions",self.session_body())
        path = f"/v1/farms/{legacy.FARM_A}/milk/sessions/{session['id']}/dispositions"
        def write(reference):
            from fastapi.testclient import TestClient
            with TestClient(self.app) as client:
                return client.post(path,json=self.disposition_body(quantity="10",reference=reference),
                                   headers=legacy.HerdEndpointTests.headers(key=reference))
        responses = await asyncio.gather(asyncio.to_thread(write,"concurrent-disposition-a"),
                                         asyncio.to_thread(write,"concurrent-disposition-b"))
        self.assertEqual(sorted(r.status_code for r in responses),[201,409])
        result = await self.req(f"milk/sessions/{session['id']}/reconciliation")
        self.assertEqual((result["accounted_quantity"],result["unaccounted_quantity"],result["version"]),("10","2.5",2))

    def reproduction_body(self, animal_id, **fields):
        return dict(dict(animal_id=animal_id, kind="pregnancy_exam", occurred_at=T2, description="recorded human exam",
                         source="veterinary log", reference="exam-1", exam_result="inconclusive", exam_method="documented method"), **fields)

    async def test_no_exam_and_legacy_narrative_remain_unknown_without_confirmed_birth(self):
        animal = await self.animal()
        path = f"animals/{animal['id']}/reproduction-summary"
        empty = await self.req(path)
        self.assertEqual(empty["exam_status"], "not_recorded")
        self.assertIsNone(empty["latest_exam"])
        self.assertEqual((empty["expected_births"],empty["confirmed_births"]),([],[]))
        await self.req("reproduction",dict(animal_id=animal["id"],kind="pregnancy",occurred_at=T0,
                                         source="older notebook",description="pregnancy narrative"))
        self.assertIsNone((await self.req(path))["latest_exam"])
        self.assertEqual((await self.req(path))["exam_status"],"not_recorded")

    async def test_breeding_exam_expected_date_and_actual_birth_are_separate_for_all_species(self):
        for species in ("goat","sheep","cattle"):
            with self.subTest(species=species):
                dam, sire = await self.animal(species), await self.animal(species,sex="male")
                mating = await self.req("reproduction",dict(animal_id=dam["id"],mate_id=sire["id"],kind="mating",
                                       occurred_at=T0,description="observed breeding",source="breeding log",reference=f"mating-{species}"))
                exam = await self.req("reproduction",self.reproduction_body(dam["id"],exam_result="positive",
                                      related_event_id=mating["id"],reference=f"exam-{species}"))
                expected_body = dict(animal_id=dam["id"],kind="expected_birth",occurred_at=T2,expected_birth_at="2027-01-03T08:00:00Z",
                                     related_event_id=exam["id"],description="practitioner supplied date",source="care plan",reference=f"expected-{species}")
                expected = await self.req("reproduction",expected_body,key=f"expected-birth-stable-{species}")
                self.assertEqual(await self.req("reproduction",expected_body,key=f"expected-birth-stable-{species}",status=200), expected)
                self.assertEqual(expected["species"],species)
                summary = await self.req(f"animals/{dam['id']}/reproduction-summary")
                self.assertEqual(summary["latest_exam"]["exam_result"],"positive")
                self.assertEqual(summary["expected_births"][0]["id"],expected["id"])
                self.assertEqual(summary["confirmed_births"],[])
                self.assertEqual(len([item for item in (await self.req("animals"))["items"] if item["species"] == species]),2)
                birth = await self.req("births",dict(dam_id=dam["id"],sire_id=sire["id"],occurred_at=T3,source="actual birth witnessed",
                                      offspring_count=1,offspring=[{"sex":"female"}],reproduction_event_id=expected["id"]))
                reread = await self.req(f"animals/{dam['id']}/reproduction-summary")
                self.assertEqual([item["id"] for item in reread["confirmed_births"]],[birth["id"]])
                self.assertEqual(reread["expected_births"][0]["expected_birth_at"],"2027-01-03T08:00:00Z")
                self.assertEqual(reread["latest_exam"]["id"],exam["id"])

    async def test_insemination_and_explicit_exam_outcomes_are_source_bound(self):
        dam = await self.animal()
        body = dict(animal_id=dam["id"],kind="insemination",occurred_at=T0,source="insemination log",
                    description="actual procedure",semen_ref="batch-S1",reference="insemination-1")
        event = await self.req("reproduction",body,key="insemination-stable")
        self.assertEqual(event["semen_ref"],"batch-S1")
        self.assertEqual(event["recorded_by"],"actor-owner")
        await self.req("reproduction",body,status=409)
        await self.req("reproduction",dict(body,semen_ref=None,reference="incomplete"),status=422)
        for value,time in (("negative",T1),("inconclusive",T2),("positive",T3)):
            exam = await self.req("reproduction",self.reproduction_body(dam["id"],exam_result=value,
                                   occurred_at=time,reference=f"outcome-{value}",related_event_id=event["id"]))
            self.assertEqual(exam["exam_result"],value)
        await self.req("reproduction",self.reproduction_body(dam["id"],exam_result=None),status=422)
        await self.req("reproduction",dict(body,reference="mix-fields",exam_result="positive"),status=422)

    async def test_reproduction_references_cannot_cross_animal_scope_kind_lifecycle_or_chronology(self):
        dam, other, male = await self.animal(),await self.animal(),await self.animal(sex="male")
        exam = await self.req("reproduction",self.reproduction_body(dam["id"],exam_result="negative"))
        expected = dict(animal_id=dam["id"],kind="expected_birth",occurred_at=T3,expected_birth_at="2027-01-03T08:00:00Z",
                        related_event_id=exam["id"],description="expected date",source="record",reference="date-1")
        await self.req("reproduction",expected,status=422)
        for fields in ({"animal_id":male["id"]}, {"animal_id":other["id"],"related_event_id":exam["id"]},
                       {"occurred_at":T0,"related_event_id":exam["id"]}):
            with self.subTest(fields=fields):
                await self.req("reproduction",dict(self.reproduction_body(dam["id"]),**fields),status=422)
        await self.req("reproduction",self.reproduction_body(dam["id"]),farm=legacy.FARM_B,status=404)
        await self.req("reproduction",self.reproduction_body(dam["id"]),token=legacy.TENANT_B,status=404)
        await self.req(f"animals/{dam['id']}/reproduction-summary",farm=legacy.FARM_B,status=404)
        await self.req("births",dict(dam_id=other["id"],sire_id=None,occurred_at=T3,source="witness",offspring_count=1,
                                   offspring=[{"sex":"female"}],reproduction_event_id=exam["id"]),status=422)
        await self.req(f"animals/{other['id']}/lifecycle",dict(expected_version=1,status="dead",effective_at=T1,reason="observed death"))
        await self.req("reproduction",self.reproduction_body(other["id"],reference="late-record"),status=422)

    async def test_cycle_cannot_end_before_recorded_session(self):
        dam = await self.animal()
        cycle = await self.req("milk/lactations",dict(animal_id=dam["id"],birth_id=None,started_at=T0,source="cycle log"))
        await self.req("milk/sessions",dict(self.session_body(),level="individual",subject_id=dam["id"],lactation_id=cycle["id"]))
        await self.req(f"milk/lactations/{cycle['id']}/end",dict(expected_version=1,ended_at="2026-12-01T06:30:00Z",source="closure log"),status=422)

    async def test_identity_cannot_invalidate_milk_or_reproductive_facts(self):
        dam = await self.animal()
        await self.req("milk/sessions",dict(self.session_body(),level="individual",subject_id=dam["id"]))
        for fields in ({"species":"cattle"},{"sex":"male"}):
            with self.subTest(fields=fields):
                await self.req(f"animals/{dam['id']}/corrections",dict(expected_version=1,changes=fields,reason="identity audit"),status=422)
        sire = await self.animal(sex="male")
        await self.req("reproduction",dict(animal_id=dam["id"],mate_id=sire["id"],kind="mating",occurred_at=T2,
                                         source="breeding log",reference="mating-for-identity",description="recorded"))
        await self.req(f"animals/{sire['id']}/corrections",dict(expected_version=1,changes={"sex":"female"},reason="identity audit"),status=422)

    async def test_backdated_exit_cannot_strand_later_milk_or_reproduction(self):
        for domain in ("milk","reproduction"):
            with self.subTest(domain=domain):
                animal = await self.animal()
                if domain == "milk":
                    await self.req("milk/sessions",dict(self.session_body(),level="individual",subject_id=animal["id"],session_ref="exit-source"))
                else:
                    await self.req("reproduction",self.reproduction_body(animal["id"]))
                await self.req(f"animals/{animal['id']}/lifecycle",dict(expected_version=1,status="sold",effective_at=T0,reason="late exit record"),status=422)
                await self.req(f"animals/{animal['id']}/lifecycle",dict(expected_version=1,status="sold",effective_at=T3,reason="actual exit"))

    async def test_expected_birth_link_cannot_be_reused_to_duplicate_confirmed_offspring(self):
        dam = await self.animal()
        exam = await self.req("reproduction",self.reproduction_body(dam["id"],exam_result="positive"))
        body = dict(dam_id=dam["id"],sire_id=None,occurred_at=T3,source="actual record",offspring_count=1,
                    offspring=[{"sex":"female"}],reproduction_event_id=exam["id"])
        first = await self.req("births",body,key="confirmed-birth-identity")
        self.assertEqual(await self.req("births",body,key="confirmed-birth-identity",status=200),first)
        await self.req("births",body,status=409)
        self.assertEqual(len((await self.req("animals"))["items"]),2)

    async def test_conflicting_exams_remain_visible_and_are_not_resolved_by_uuid_order(self):
        dam = await self.animal()
        first = await self.req("reproduction",self.reproduction_body(dam["id"],exam_result="negative"))
        second = await self.req("reproduction",self.reproduction_body(dam["id"],exam_result="positive",reference="exam-second-source"))
        result = await self.req(f"animals/{dam['id']}/reproduction-summary")
        self.assertEqual(result["exam_status"],"conflicting")
        self.assertIsNone(result["latest_exam"])
        self.assertEqual({item["id"] for item in result["latest_exams"]},{first["id"],second["id"]})

    async def test_fresh_restart_preserves_history_and_offline_batch_replay_exactly(self):
        session = await self.req("milk/sessions",self.session_body())
        request = dict(operations=[dict(operation_id="batch-milk-disposition-v7",kind="milk/sessions/{resource_id}/dispositions",
                                       resource_id=session["id"],payload=self.disposition_body())])
        receipt = await self.req("events:batch",request,status=200)
        self.assertEqual(receipt["results"][0]["status"],"accepted")
        before = await self.req(f"milk/sessions/{session['id']}/reconciliation")
        restarted = create_app(self.path,self.access,clock=lambda:"2026-12-07T12:00:00Z")
        client = legacy.HerdEndpointTests.new_client(restarted)
        self.addAsyncCleanup(client.aclose)
        response = await client.post(f"/v1/farms/{legacy.FARM_A}/events:batch",json=request,
                                     headers=legacy.HerdEndpointTests.headers())
        self.assertEqual(response.status_code,200)
        replay = response.json()["results"][0]
        self.assertTrue(replay["replay"])
        self.assertEqual(replay["receipt"],receipt["results"][0]["receipt"])
        current = await client.get(f"/v1/farms/{legacy.FARM_A}/milk/sessions/{session['id']}/reconciliation",
                                   headers=legacy.HerdEndpointTests.headers())
        self.assertEqual(current.json(),before)

    async def test_distinct_expected_date_cannot_reuse_already_confirmed_breeding_evidence(self):
        dam = await self.animal()
        exam = await self.req("reproduction",self.reproduction_body(dam["id"],exam_result="positive"))
        expected = await self.req("reproduction",dict(animal_id=dam["id"],kind="expected_birth",occurred_at=T2,
                                 expected_birth_at="2027-01-03T08:00:00Z",related_event_id=exam["id"],
                                 source="care plan",description="recorded expectation",reference="linked-expectation"))
        body = dict(dam_id=dam["id"],sire_id=None,occurred_at=T3,source="actual record",offspring_count=1,
                    offspring=[{"sex":"female"}],reproduction_event_id=expected["id"])
        await self.req("births",body)
        await self.req("births",dict(body,reproduction_event_id=exam["id"]),status=409)
        self.assertEqual(len((await self.req("animals"))["items"]),2)

    async def test_legacy_unknown_sex_can_be_supported_without_changing_milk_history(self):
        animal = await self.animal(sex="unknown")
        observation = await self.req("milk/observations",dict(level="individual",subject_id=animal["id"],quantity="1",unit="L",
                                     interval_start=T0,interval_end=T1,source="legacy notebook",disposition="produced"))
        corrected = await self.req(f"animals/{animal['id']}/corrections",dict(expected_version=1,changes={"sex":"female"},
                                  reason="sex confirmed from source"))
        self.assertEqual(corrected["sex"],"female")
        self.assertEqual((await self.req("milk/observations"))["items"][0],observation)

    async def test_boundary_whitespace_cannot_duplicate_session_source_or_subject(self):
        session = await self.req("milk/sessions",self.session_body())
        for fields in ({"session_ref":" milking-log-1 ","subject_id":"tank-B"},
                       {"session_ref":"new-reference","subject_id":" tank-A "}):
            with self.subTest(fields=fields):
                await self.req("milk/sessions",dict(self.session_body(),**fields),status=409)
        path = f"milk/sessions/{session['id']}/dispositions"
        await self.req(path,self.disposition_body())
        await self.req(path,self.disposition_body(expected_version=2,reference=" disposition-1 "),status=409)

    async def test_birth_bound_correction_cannot_place_known_mating_before_sire_birth(self):
        dam, sire = await self.animal(),await self.animal(sex="male")
        await self.req("reproduction",dict(animal_id=dam["id"],mate_id=sire["id"],kind="mating",occurred_at=T0,
                                         source="breeding book",description="actual breeding",reference="mating-source"))
        await self.req(f"animals/{sire['id']}/corrections",dict(expected_version=1,changes={"birth":{"mode":"known","date":"2026-12-02"}},
                              reason="birth record"),status=422)

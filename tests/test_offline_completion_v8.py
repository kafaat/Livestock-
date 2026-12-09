"""P01/A10 offline journeys in actual Chromium and six native HTTP services.

No inherited test methods, mocked owners, invented receipts, or unresolved ID
substitution. Test-only Access provisioning is local to this isolated stack.
Optional evidence contains synthetic domain data, never browser credentials.
"""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import unittest
from uuid import uuid4

from playwright.async_api import expect

from tests import test_browser_application_v6 as live
from tests import test_browser_completion_v7 as completion
from tests import test_browser_core_acceptance_v6 as core_live


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish_service_logs(log_root, evidence_root):
    """Publish flat, non-overwriting evidence compatible with the lab ledger."""
    planned = {}
    for run in sorted(log_root.iterdir()):
        if run.is_symlink() or not run.is_dir():
            raise ValueError(f"Unexpected service log entry: {run.name}")
        for source in sorted(run.iterdir()):
            if source.is_symlink() or not source.is_file():
                raise ValueError(f"Unexpected service log file: {source.name}")
            target = evidence_root / f"offline-service-{run.name}-{source.name}"
            if target in planned:
                raise ValueError(f"Colliding service log name: {target.name}")
            if target.exists() or target.is_symlink():
                raise FileExistsError(target)
            planned[target] = source
    created = []
    staged = []
    # Keep incomplete bytes outside the ledger; hard-link publication is atomic
    # per file and refuses to replace a concurrent publisher's evidence.
    # A deterministic sibling directory is an exclusive publication guard.
    # An interrupted publisher leaves it behind: refuse reuse, preserve evidence,
    # and require a fresh run directory rather than guessing ownership.
    staging = evidence_root.parent / f".{evidence_root.name}.offline-evidence-pending"
    staging.mkdir(mode=0o700)
    try:
        sync_directory(evidence_root.parent)
        for target, source in planned.items():
            pending = staging / target.name
            with source.open("rb") as incoming, pending.open("xb") as outgoing:
                staged.append(pending)
                shutil.copyfileobj(incoming, outgoing)
                outgoing.flush()
                os.fsync(outgoing.fileno())
        sync_directory(staging)
        for target, pending in zip(planned, staged):
            os.link(pending, target)
            created.append(target)
        sync_directory(evidence_root)
    except BaseException as error:
        rollback_failed = False
        for path in reversed(created + staged):
            try:
                path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                rollback_failed = True
                error.add_note(f"Evidence rollback failed for {path.name}: {cleanup_error}")
        if not rollback_failed:
            try:
                staging.rmdir()
            except OSError as cleanup_error:
                error.add_note(f"Evidence staging cleanup failed: {cleanup_error}")
        raise
    else:
        for pending in staged:
            pending.unlink()
        staging.rmdir()
        sync_directory(evidence_root.parent)


class OfflineCompletionV8Tests(unittest.IsolatedAsyncioTestCase):
    login = live.BrowserApplicationTests.login
    records = live.BrowserApplicationTests.records
    add_animal = live.BrowserApplicationTests.add_animal
    command = completion.BrowserCompletionTests.command
    query = core_live.BrowserCoreAcceptanceTests.query

    @classmethod
    def setUpClass(cls):
        live.BrowserApplicationTests.setUpClass.__func__(cls)
        cls.evidence_root = Path(os.environ["LIVESTOCK_OFFLINE_EVIDENCE_DIR"]) if os.environ.get("LIVESTOCK_OFFLINE_EVIDENCE_DIR") else None
        if cls.evidence_root:
            cls.evidence_root.mkdir(parents=True, exist_ok=True)
        cls.second_farm = str(uuid4())
        with closing(sqlite3.connect(cls.state / "access.sqlite3")) as con, con:
            con.execute("INSERT INTO farms (id,tenant_id,name) VALUES (?,?,?)",
                        (cls.second_farm, cls.owner["tenant_id"], "مزرعة عزل الطابور"))
            con.execute("INSERT INTO memberships (tenant_id,farm_id,user_id,role) VALUES (?,?,?,?)",
                        (cls.owner["tenant_id"], cls.second_farm, cls.owner["actor_id"], "owner"))
        from services.access.app import provision
        cls.other_owner = provision(cls.state / "access.sqlite3", username="offline-other-owner", password=cls.password,
                                    display_name="مالك مؤسسة أخرى", tenant_name="مؤسسة عزل الاختبار", farm_name="مزرعة مستقلة")

    @classmethod
    def stop_stack(cls):
        try:
            if cls.process.poll() is None:
                cls.process.terminate()
            try:
                cls.process.communicate(timeout=20)
            except subprocess.TimeoutExpired as error:
                try:
                    cls.process.kill()
                    cls.process.communicate(timeout=20)
                except (OSError, subprocess.TimeoutExpired) as shutdown_error:
                    error.add_note(f"Forced stack shutdown failed: {shutdown_error}")
                raise
            if getattr(cls, "evidence_root", None):
                publish_service_logs(cls.logs, cls.evidence_root)
        except BaseException as error:
            try:
                cls.temporary.cleanup()
            except OSError as cleanup_error:
                error.add_note(f"Stack cleanup failed: {cleanup_error}")
            raise
        else:
            cls.temporary.cleanup()

    async def asyncSetUp(self):
        await live.BrowserApplicationTests.asyncSetUp(self)
        await self.page.locator("#farm-select").select_option(self.owner["farm_id"])
        await expect(self.page.locator("[data-refresh]").first).to_be_enabled()
        self.observed = {"test": self._testMethodName, "backend": "six native HTTP processes; separate real SQLite databases",
                         "browser": self.browser.version, "phone_hardware_qualified": False, "steps": []}

    async def asyncTearDown(self):
        if self.evidence_root:
            self.observed["page_errors"] = self.errors
            (self.evidence_root / (self._testMethodName + ".json")).write_text(
                json.dumps(self.observed, ensure_ascii=False, indent=2) + "\n")
            if not self.page.is_closed() and await self.page.locator("#app-shell").is_visible():
                await self.page.screenshot(path=str(self.evidence_root / (self._testMethodName + ".png")), full_page=True)

    async def fill(self, root, fields):
        for name, value in fields.items():
            control = root.locator('[name="' + name + '"]').first
            if await control.evaluate("el=>el.tagName") == "SELECT":
                await control.select_option(str(value))
            else:
                await control.fill(str(value))

    async def domain(self, page, action, fields, arrays=None):
        await expect(self.page.locator("[data-refresh]").first).to_be_enabled()
        await self.page.locator('[data-page="' + page + '"]').click()
        await self.page.locator('[data-action="' + action + '"]').click()
        dialog = self.page.locator("#domain-dialog")
        await dialog.wait_for(state="visible")
        await self.fill(dialog, fields)
        for label, rows in (arrays or {}).items():
            group = dialog.get_by_role("group", name=label + " *", exact=True)
            for index, values in enumerate(rows):
                if index:
                    await group.get_by_role("button", name="إضافة سطر", exact=True).click()
                await self.fill(group.locator(".repeat-row").nth(index), values)
        await dialog.locator("button[type=submit]").click()
        try:
            await dialog.wait_for(state="hidden", timeout=8000)
        except Exception as error:
            raise AssertionError(await dialog.inner_text()) from error
        await self.page.wait_for_function("()=>document.querySelector('#mutation-progress').hidden")

    async def queue(self):
        # Inspect the actual durable browser store; no test writes to the queue.
        return await self.page.evaluate("""async()=>{
            const db=await new Promise((resolve,reject)=>{
                const r=indexedDB.open('livestock-operations-v6',2);
                r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);
            });
            try{return await new Promise((resolve,reject)=>{
                const tx=db.transaction('operations','readonly'),r=tx.objectStore('operations').getAll();
                r.onsuccess=()=>resolve(r.result.filter(row=>!['complete','abandoned'].includes(row.state)));
                r.onerror=()=>reject(r.error);
            });}finally{db.close();}
        }""")

    async def reload_online(self):
        await self.context.set_offline(False)
        await self.page.reload()
        await self.page.locator("#app-shell").wait_for(state="visible")
        await self.page.locator("#farm-select").select_option(self.owner["farm_id"])
        await expect(self.page.locator("[data-refresh]").first).to_be_enabled()

    async def retry(self, label):
        card = self.page.locator("#pending-list .pending-card").filter(has=self.page.get_by_role("heading", name=label, exact=True))
        await card.get_by_role("button", name="إعادة المحاولة نفسها", exact=True).click()
        await self.page.wait_for_function("()=>document.querySelector('#mutation-progress').hidden")

    async def lost_then_replayed(self, label, suffix, *, initial_status=201):
        endpoint = self.url + "/api/farms/" + self.owner["farm_id"] + suffix
        attempts = []
        discarded = asyncio.Event()
        async def lose(route):
            if route.request.method != "POST":
                return await route.continue_()
            response = await route.fetch()
            self.assertEqual(response.status, initial_status, await response.text())
            self.assertEqual(route.request.headers["x-operation-actor"], self.owner["actor_id"])
            self.assertEqual(route.request.headers["x-operation-tenant"], self.owner["tenant_id"])
            attempts.append({"key": route.request.headers["idempotency-key"], "body": json.loads(route.request.post_data),
                             "status": response.status, "receipt": await response.json(), "reply_discarded": True})
            await route.abort("connectionreset")
            discarded.set()
        await self.page.route(endpoint, lose)
        try:
            await self.retry(label)
            await asyncio.wait_for(discarded.wait(), 10)
            await expect(self.page.locator("#pending-list .pending-card").filter(
                has=self.page.get_by_role("heading", name=label, exact=True))).to_contain_text("لم يصل تأكيد الحفظ")
        finally:
            await self.page.unroute(endpoint, lose)
        self.assertEqual(len(attempts), 1)
        pending = next(row for row in await self.queue() if row["intent"]["label"] == label)
        self.assertEqual(pending["state"], "uncertain")
        self.assertEqual(pending["intent"]["key"], attempts[0]["key"])
        await self.reload_online()
        async with self.page.expect_response(lambda r:r.url == endpoint and r.request.method == "POST") as received:
            await self.retry(label)
        response = await received.value
        self.assertEqual(response.status, 200, await response.text())
        await expect(self.page.locator("#pending-list .pending-card").filter(
            has=self.page.get_by_role("heading", name=label, exact=True))).to_have_count(0)
        attempts.append({"key": response.request.headers["idempotency-key"], "body": json.loads(response.request.post_data),
                         "status": response.status, "receipt": await response.json(), "reply_discarded": False})
        self.assertEqual(attempts[0]["key"], attempts[1]["key"])
        self.assertEqual(attempts[0]["body"], attempts[1]["body"])
        self.assertEqual(attempts[0]["receipt"], attempts[1]["receipt"])
        self.observed["steps"].append({"label": label, "path": suffix, "attempts": attempts})
        return attempts[1]

    async def create_read_vault(self):
        phrase = "Synthetic local offline copy 47!"
        await self.page.locator("#open-vault").click()
        await self.page.locator("#vault-passphrase").fill(phrase)
        await self.page.locator("#vault-confirm").fill(phrase)
        await self.page.locator("#vault-form button[type=submit]").click()
        await self.page.locator("#vault-dialog").wait_for(state="hidden")
        await self.page.evaluate("async()=>{await navigator.serviceWorker.ready;}")
        await self.page.wait_for_function("()=>!!navigator.serviceWorker.controller")
        return phrase

    async def replay_core_batch(self, operations):
        # Core's API processes these individual operations sequentially. This
        # is not an atomic multi-owner transaction or a dependency-ID resolver.
        response = await self.command("/events:batch", {"operations": operations})
        self.assertEqual(len(response["results"]), len(operations))
        for operation, result in zip(operations, response["results"]):
            self.assertEqual(result["operation_id"], operation["operation_id"])
            self.assertEqual((result["status"], result["replay"]), ("accepted", True))
        self.observed["steps"].append({"core_batch_replay": response, "semantics": "sequential independent owner operations"})
        return response

    def sql(self, service, statement, params):
        with closing(sqlite3.connect("file:" + str(self.state / (service + ".sqlite3")) + "?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            return [dict(row) for row in con.execute(statement, params).fetchall()]

    async def test_cold_offline_birth_weight_and_count_reconcile_survive_lost_replies_and_core_batch(self):
        await self.page.set_viewport_size({"width": 390, "height": 844})
        dam = await self.add_animal("offline-birth-dam", "sheep")
        group = await self.command("/groups", {"name": "عددان يتحولان إلى أفراد", "species": "sheep", "counted_headcount": 2,
                                               "effective_at": "2026-12-01T10:00:00Z"})
        before = await self.records("/headcount")
        phrase = await self.create_read_vault()
        await self.context.set_offline(True)
        await self.domain("records", "core-birth", {"dam_id": dam["id"], "occurred_at": "2026-12-02T10:00",
            "source": "سجل ولادة مرصودة دون اتصال", "offspring_count": "2"},
            {"بيانات كل مولود": [{"sex": "female", "tag": "offline-lamb-one"}, {"sex": "male", "tag": "offline-lamb-two"}]})
        await self.domain("records", "core-weight-evidence", {"$animal_id": dam["id"], "quantity": "35.125", "unit": "kg",
            "observed_at": "2026-12-02T11:00", "method": "fixture scale", "source": "وزن أصلي محفوظ", "measurement_basis": "measured"})
        await self.domain("groups", "core-reconcile", {"$group_id": group["id"], "expected_version": "1",
            "effective_at": "2026-12-02T09:00"}, {"الأفراد المرصودون من العدد القائم": [
                {"species": "sheep", "sex": "female", "tag": "offline-counted-one", "mode": "unknown"},
                {"species": "sheep", "sex": "male", "tag": "offline-counted-two", "mode": "unknown"}]})
        await expect(self.page.locator("#pending-list .pending-card")).to_have_count(3)
        original = await self.queue()
        self.assertTrue(all(row["state"] == "ready" for row in original))
        await self.page.reload()
        await self.page.locator("#login-panel").wait_for(state="visible")
        await self.page.locator("#offline-access summary").click()
        await self.page.locator("#offline-username").fill("browser-owner")
        await self.page.locator("#offline-passphrase").fill(phrase)
        await self.page.locator("#offline-unlock-form button[type=submit]").click()
        await self.page.locator("#app-shell").wait_for(state="visible")
        await self.page.locator("#farm-select").select_option(self.owner["farm_id"])
        await expect(self.page.locator("#offline-mode-notice")).to_be_visible()
        await expect(self.page.locator("#pending-list .pending-card")).to_have_count(3)
        self.assertEqual([row["intent"] for row in await self.queue()], [row["intent"] for row in original])
        await self.context.set_offline(False)
        await self.retry(original[0]["intent"]["label"])
        self.assertTrue(all(row["state"] == "ready" for row in await self.queue()))
        self.assertFalse(any(row["dam_id"] == dam["id"] for row in (await self.records("/births"))["items"]))
        await self.page.locator("#offline-connect").click()
        await self.login("browser-owner")
        await self.page.locator("#farm-select").select_option(self.owner["farm_id"])
        await expect(self.page.locator("#pending-list .pending-card")).to_have_count(3)
        birth = await self.lost_then_replayed("تسجيل ولادة مؤكدة ومواليدها", "/births")
        weight = await self.lost_then_replayed("تسجيل وزن ونوع دليله", "/animals/" + dam["id"] + "/weights")
        reconcile = await self.lost_then_replayed("تعريف أفراد من الجرد العددي", "/groups/" + group["id"] + "/reconcile")
        batch = await self.replay_core_batch([
            {"operation_id": birth["key"], "kind": "births", "payload": birth["body"]},
            {"operation_id": weight["key"], "kind": "animals/{resource_id}/weights", "resource_id": dam["id"], "payload": weight["body"]},
            {"operation_id": reconcile["key"], "kind": "groups/{resource_id}/reconcile", "resource_id": group["id"], "payload": reconcile["body"]}])
        self.assertEqual([result["receipt"] for result in batch["results"]], [birth["receipt"], weight["receipt"], reconcile["receipt"]])
        births = [row for row in (await self.records("/births"))["items"] if row["dam_id"] == dam["id"]]
        self.assertEqual(len(births), 1)
        self.assertEqual(len(births[0]["offspring"]), 2)
        self.assertEqual(len((await self.records("/animals/" + dam["id"] + "/weights"))["items"]), 1)
        snapshot = await self.query("groups", "core-snapshot", {"$group_id": group["id"]}, "/snapshot")
        self.assertEqual((snapshot["counted_headcount"], snapshot["identified_headcount"], snapshot["total_headcount"]), (0, 2, 2))
        self.assertEqual(len(set(snapshot["animal_ids"])), 2)
        after = await self.records("/headcount")
        self.assertEqual(after["total_headcount"], before["total_headcount"] + 2)
        self.assertEqual(after["counted_headcount"], before["counted_headcount"] - 2)
        self.assertEqual(after["identified_headcount"], before["identified_headcount"] + 4)
        ids = [birth["receipt"]["id"], weight["receipt"]["id"], reconcile["receipt"]["id"]]
        facts = self.sql("herd", "SELECT id,kind FROM core_facts WHERE tenant_id=? AND farm_id=? AND id IN (?,?,?)",
                         (self.owner["tenant_id"], self.owner["farm_id"], *ids))
        # A reconciliation receipt identifies the group. Its conserved count and
        # members persist in versioned group/membership tables, not a birth fact.
        self.assertEqual({row["id"] for row in facts}, {birth["receipt"]["id"]})
        measured = self.sql("herd", "SELECT id,animal_id FROM weights WHERE tenant_id=? AND farm_id=? AND id=?",
                            (self.owner["tenant_id"], self.owner["farm_id"], weight["receipt"]["id"]))
        self.assertEqual(len(measured), 1)
        states = self.sql("herd", "SELECT version,counted_headcount FROM core_group_states WHERE tenant_id=? AND farm_id=? AND group_id=? ORDER BY version",
                          (self.owner["tenant_id"], self.owner["farm_id"], group["id"]))
        members = self.sql("herd", "SELECT animal_id,animal_version FROM core_memberships WHERE tenant_id=? AND farm_id=? AND group_id=?",
                           (self.owner["tenant_id"], self.owner["farm_id"], group["id"]))
        self.assertEqual(states, [{"version": 1, "counted_headcount": 2}, {"version": 2, "counted_headcount": 0}])
        self.assertEqual({row["animal_id"] for row in members}, set(snapshot["animal_ids"]))
        self.assertEqual(len(members), 2)
        self.observed.update({"queue_before_cold_reload": original, "before_headcount": before, "after_headcount": after,
                              "final_group": snapshot, "database_facts": facts, "database_weights": measured,
                              "database_group_states": states, "database_memberships": members,
                              "execution": "three independently replayable queued operations; manual sequential retry; Core batch of same operation IDs"})
        self.assertEqual(await self.queue(), [])
        self.assertTrue(await self.page.evaluate("document.documentElement.scrollWidth<=window.innerWidth+1"))
        self.assertEqual(self.errors, [])

    async def test_medication_feed_and_signed_projection_replay_use_confirmed_dependent_references(self):
        animal = await self.add_animal("offline-clinical-and-feed")
        product = "documented fixture product"
        medicine = await self.command("/material-lots", {"kind": "medication", "product": product,
            "batch_ref": "offline-medication-batch", "supplier_ref": "local fixture receipt", "source": "سند استلام موثق",
            "location": "store", "received_at": "2026-12-01T08:00:00Z", "quantity": "10", "unit": "mL",
            "total_cost": "1.01", "currency": "QAR"})
        plan = await self.command("/health/records", {"animal_id": animal["id"], "kind": "treatment_plan",
            "occurred_at": "2026-12-01T09:00:00Z", "source": "مرجع خطة المختص في بيانات الاختبار",
            "description": "خطة موثقة سابقة؛ لا تثبت الإعطاء", "product": product})
        feed = await self.command("/feed-lots", {"name": "offline-confirmed-feed-lot", "quantity": "4", "unit": "kg",
            "total_cost": "12.00", "currency": "QAR", "received_at": "2026-12-01T08:00:00Z"})
        await self.reload_online()
        await self.context.set_offline(True)
        await self.domain("records", "core-clinical", {"animal_id": animal["id"], "kind": "administration",
            "occurred_at": "2026-12-02T10:00", "source": "سجل إعطاء بشري موثق", "description": "واقعة في دفتر الاختبار",
            "plan_id": plan["id"], "product": product, "quantity": "3", "unit": "mL", "product_lot_ref": medicine["id"]})
        await self.page.locator('[data-page="feeds"]').click()
        await self.page.locator("#open-issue").click()
        await self.fill(self.page.locator("#issue-dialog"), {"animal_id": animal["id"], "lot_id": feed["id"],
            "quantity": "1.5", "unit": "kg", "occurred_at": "2026-12-02T10:00", "note": "صرف مخزون مرصود دون اتصال"})
        await self.page.locator("#issue-form button[type=submit]").click()
        await self.page.locator("#issue-dialog").wait_for(state="hidden")
        await expect(self.page.locator("#pending-list .pending-card")).to_have_count(2)
        original = await self.queue()
        await self.reload_online()
        self.assertEqual([row["intent"] for row in await self.queue()], [row["intent"] for row in original])
        admin = await self.lost_then_replayed("إضافة واقعة إلى السجل الصحي", "/health/records")
        issue = await self.lost_then_replayed("صرف علف للحيوان offline-clinical-and-feed", "/feed-issues")
        self.assertEqual(admin["receipt"]["withdrawal_status"], "undetermined")
        await self.replay_core_batch([{"operation_id": admin["key"], "kind": "health/records", "payload": admin["body"]}])
        # Only the confirmed administration receipt supplies the next link ID.
        await self.context.set_offline(True)
        await self.domain("records", "material-link", {"lot_id": medicine["id"], "administration_id": admin["receipt"]["id"],
            "from_location": "store", "reason": "مطابقة واقعة الإعطاء المؤكدة مع المخزون"})
        await self.reload_online()
        link = await self.lost_then_replayed("فتح مطابقة دواء مع إعطاء مسجل", "/material-reconciliations")
        # The resolve step is queued only after the actual link receipt exists.
        await self.context.set_offline(True)
        await self.domain("records", "material-resolve", {"$link_id": link["receipt"]["id"], "expected_version": "1"})
        await self.reload_online()
        movement = await self.lost_then_replayed("مطابقة الإعطاء وصرف الكمية الموثقة",
                                                "/material-reconciliations/" + link["receipt"]["id"] + "/resolve")
        self.assertEqual((movement["receipt"]["quantity"], movement["receipt"]["cost"]), ("3", "0.30"))
        self.assertEqual((issue["receipt"]["quantity_kg"], issue["receipt"]["cost"]), ("1.5", "4.50"))
        events = (await self.records("/supply/outbox"))["items"]
        emitted = [row for row in events if row["envelope"]["resource_id"] in {issue["receipt"]["id"], movement["receipt"]["id"]}]
        self.assertEqual(len(emitted), 2)
        for event in emitted:
            self.assertEqual(event["envelope"]["producer"], "supply-service")
            await self.context.set_offline(True)
            await self.domain("sync", "supply-dispatch", {"event_id": event["envelope"]["event_id"]})
            await self.reload_online()
            delivered = await self.lost_then_replayed("إعادة تسليم حدث الأعلاف", "/supply/outbox/dispatch", initial_status=200)
            self.assertEqual(delivered["receipt"]["envelope"], event["envelope"])
            self.assertTrue(delivered["receipt"]["receipt"])
            self.assertTrue(delivered["receipt"]["acknowledged_at"])
        health = [row for row in (await self.records("/health/records"))["items"] if row["animal_id"] == animal["id"]]
        self.assertEqual(sum(row["kind"] == "administration" for row in health), 1)
        links = [row for row in (await self.records("/material-reconciliations"))["items"] if row["administration_id"] == admin["receipt"]["id"]]
        self.assertEqual(len(links), 1)
        self.assertEqual((links[0]["status"], links[0]["movement_id"]), ("reconciled", movement["receipt"]["id"]))
        moves = (await self.records("/material-lots/" + medicine["id"] + "/movements"))["items"]
        self.assertEqual(len(moves), 1)
        medicine_after = next(row for row in (await self.records("/material-lots"))["items"] if row["id"] == medicine["id"])
        feed_after = next(row for row in (await self.records("/feed-lots"))["items"] if row["id"] == feed["id"])
        self.assertEqual((medicine_after["remaining_quantity"], medicine_after["remaining_cost"]), ("7", "0.71"))
        self.assertEqual((feed_after["remaining_quantity_kg"], feed_after["remaining_cost"]), ("2.5", "7.50"))
        summary = await self.query("finance", "finance-summary", {}, "/reports/summary")
        cost = next(row for row in summary["by_currency"] if row["currency"] == "QAR")
        self.assertEqual((cost["acquisition_cost"], cost["feed_expense"], cost["material_acquisition"], cost["material_expense"]),
                         ("12.00", "4.50", "1.01", "0.30"))
        event_ids = [row["envelope"]["event_id"] for row in emitted]
        projected = self.sql("economics", "SELECT event_id,producer,source_sequence,projected_json FROM economic_receipts "
                             "WHERE tenant_id=? AND farm_id=? AND event_id IN (?,?)",
                             (self.owner["tenant_id"], self.owner["farm_id"], *event_ids))
        self.assertEqual(len(projected), 2)
        self.assertEqual({row["event_id"] for row in projected}, set(event_ids))
        clinical = self.sql("herd", "SELECT id,kind FROM core_facts WHERE tenant_id=? AND farm_id=? AND id=?",
                            (self.owner["tenant_id"], self.owner["farm_id"], admin["receipt"]["id"]))
        dispenses = self.sql("operations", "SELECT id FROM material_movements WHERE tenant_id=? AND farm_id=? AND lot_id=?",
                             (self.owner["tenant_id"], self.owner["farm_id"], medicine["id"]))
        issues = self.sql("operations", "SELECT id,quantity_mg,cost_minor FROM feed_issues WHERE tenant_id=? AND farm_id=? AND lot_id=?",
                          (self.owner["tenant_id"], self.owner["farm_id"], feed["id"]))
        self.assertEqual((len(clinical), len(dispenses), len(issues)), (1, 1, 1))
        self.observed.update({"confirmed_prerequisites": {"animal": animal["id"], "plan": plan["id"], "medicine_lot": medicine["id"], "feed_lot": feed["id"]},
            "execution": "administration and feed issue are independent queued drafts; link and resolve explicitly follow confirmed receipts; source delivery is signed owner HTTP",
            "queue_before_reload": original, "medication_stock": medicine_after, "feed_stock": feed_after,
            "economics_QAR": cost, "database_clinical": clinical, "database_dispenses": dispenses,
            "database_feed_issues": issues, "database_economic_receipts": projected})
        self.assertEqual(await self.queue(), [])
        self.assertEqual(self.errors, [])

    async def test_saved_intent_stays_with_actor_tenant_farm_and_current_role_is_rechecked(self):
        animal = await self.add_animal("offline-authority-target")
        await self.context.set_offline(True)
        await self.domain("records", "core-weight-evidence", {"$animal_id": animal["id"], "quantity": "21.5", "unit": "kg",
            "observed_at": "2026-12-02T11:00", "method": "fixture scale", "source": "scoped pending measurement", "measurement_basis": "measured"})
        original = (await self.queue())[0]
        intent = original["intent"]
        await self.context.set_offline(False)
        await self.page.locator("#farm-select").select_option(self.second_farm)
        await expect(self.page.locator("#pending-list .pending-card")).to_have_count(0)
        wrong_farm = await self.context.request.get(self.url + "/api/farms/" + self.second_farm + "/animals/" + animal["id"])
        self.assertEqual(wrong_farm.status, 404)
        await self.page.locator("#farm-select").select_option(self.owner["farm_id"])
        await expect(self.page.locator("#pending-list .pending-card")).to_have_count(1)
        await expect(self.page.locator("#logout")).to_be_enabled()
        self.page.once("dialog", lambda dialog: dialog.accept())
        await self.page.locator("#logout").click()
        await self.page.locator("#login-panel").wait_for(state="visible")
        for username in ("browser-accountant", "offline-other-owner"):
            await self.login(username)
            await expect(self.page.locator("#pending-list .pending-card")).to_have_count(0)
            session = await (await self.context.request.get(self.url + "/api/session")).json()
            response = await self.context.request.post(self.url + intent["path"], data=json.loads(intent["body"]), headers={
                "Origin": self.url, "X-CSRF-Token": session["csrf_token"], "Idempotency-Key": intent["key"],
                "X-Operation-Actor": self.owner["actor_id"], "X-Operation-Tenant": self.owner["tenant_id"]})
            self.assertEqual(response.status, 403)
            rejected = await response.json()
            self.assertEqual(rejected["error"]["code"], "OPERATION_SCOPE_CHANGED")
            self.observed["steps"].append({"current_actor": session["user"]["id"], "current_tenant": session["user"]["tenant_id"],
                                          "original_actor_tenant_replay_rejection": rejected})
            if username == "offline-other-owner":
                unauthorized = await self.context.request.get(self.url + "/api/farms/" + self.owner["farm_id"] + "/animals")
                self.assertEqual(unauthorized.status, 403)
                self.observed["cross_tenant_read_status"] = unauthorized.status
            await self.page.locator("#logout").click()
            await self.page.locator("#login-panel").wait_for(state="visible")
        with closing(sqlite3.connect(self.state / "access.sqlite3")) as con, con:
            con.execute("UPDATE memberships SET role='viewer' WHERE tenant_id=? AND farm_id=? AND user_id=?",
                        (self.owner["tenant_id"], self.owner["farm_id"], self.owner["actor_id"]))
        try:
            await self.login("browser-owner")
            await self.page.locator("#farm-select").select_option(self.owner["farm_id"])
            await expect(self.page.locator("#open-animal")).to_be_hidden()
            await expect(self.page.locator("#pending-list .pending-card")).to_have_count(1)
            endpoint = self.url + intent["path"]
            async with self.page.expect_response(lambda r:r.url == endpoint and r.request.method == "POST") as received:
                await self.retry(intent["label"])
            response = await received.value
            self.assertEqual(response.status, 403)
            await expect(self.page.locator("#pending-list")).to_contain_text("لم يبدأ إرساله")
            pending = next(row for row in await self.queue() if row["intent"]["key"] == intent["key"])
            self.assertEqual((pending["intent"], pending["state"]), (intent, "ready"))
            self.assertEqual((await self.records("/animals/" + animal["id"] + "/weights"))["items"], [])
            self.observed["current_role_rejection"] = await response.json()
            self.observed["pending_after_current_role_rejection"] = pending
        finally:
            with closing(sqlite3.connect(self.state / "access.sqlite3")) as con, con:
                con.execute("UPDATE memberships SET role='owner' WHERE tenant_id=? AND farm_id=? AND user_id=?",
                            (self.owner["tenant_id"], self.owner["farm_id"], self.owner["actor_id"]))
        self.page.once("dialog", lambda dialog: dialog.accept())
        await self.page.locator("#logout").click()
        await self.page.locator("#login-panel").wait_for(state="visible")
        await self.login("browser-owner")
        await self.page.locator("#farm-select").select_option(self.owner["farm_id"])
        replay = await self.lost_then_replayed(intent["label"], "/animals/" + animal["id"] + "/weights")
        self.assertEqual(replay["key"], intent["key"])
        final = (await self.records("/animals/" + animal["id"] + "/weights"))["items"]
        self.assertEqual(len(final), 1)
        self.assertEqual(final[0]["recorded_by"], self.owner["actor_id"])
        self.observed.update({"original_intent": intent, "other_farm_read_status": wrong_farm.status, "final_weight": final[0]})
        self.assertEqual(await self.queue(), [])
        self.assertEqual(self.errors, [])

    async def test_offline_membership_first_conflict_survives_reload_for_explicit_review(self):
        animal = await self.add_animal("offline-conflict-target")
        other = await self.add_animal("offline-conflict-winner")
        group = await self.command("/groups", {"name": "مجموعة تعارض محفوظ", "species": "goat", "counted_headcount": 0,
                                                "effective_at": "2026-12-01T10:00:00Z"})
        fields = {"$group_id": group["id"], "animal_id": animal["id"], "direction": "enter", "expected_version": "1",
                  "expected_animal_version": "1", "effective_at": "2026-12-02T10:01"}
        await self.context.set_offline(True)
        await self.domain("groups", "core-move", fields)
        original = (await self.queue())[0]
        await self.context.set_offline(False)
        winner = await self.command("/groups/" + group["id"] + "/moves", {
            "animal_id": other["id"], "direction": "enter", "expected_version": 1,
            "expected_animal_version": 1, "effective_at": "2026-12-02T10:00:00Z",
            "from_group_id": None, "expected_source_version": None})
        endpoint = self.url + "/api/farms/" + self.owner["farm_id"] + "/groups/" + group["id"] + "/moves"
        async with self.page.expect_response(lambda r:r.url == endpoint and r.request.method == "POST") as received:
            await self.retry(original["intent"]["label"])
        response = await received.value
        self.assertEqual(response.status, 409)
        self.observed["steps"].append({"first_rejection": await response.json(), "winner": winner,
                                      "original_intent": original["intent"], "queue_after_rejection": await self.queue()})
        await expect(self.page.locator("#pending-list .pending-card")).to_have_count(1)
        await self.reload_online()
        pending = (await self.queue())[0]
        self.assertEqual(pending["state"], "conflict")
        self.assertEqual(pending["intent"], original["intent"])
        await expect(self.page.locator("#pending-list")).to_contain_text("تعارض")
        await self.page.locator("#pending-list summary").click()
        await expect(self.page.locator("#pending-list")).to_contain_text(animal["id"])
        if self.evidence_root:
            await self.page.screenshot(path=str(self.evidence_root / (self._testMethodName + "-retained-conflict.png")), full_page=True)
        async with self.page.expect_response(lambda r:r.url == endpoint and r.request.method == "POST") as same_again:
            await self.retry(original["intent"]["label"])
        unchanged = await same_again.value
        self.assertEqual(unchanged.status, 409)
        self.assertEqual(unchanged.request.headers["idempotency-key"], original["intent"]["key"])
        self.assertEqual(unchanged.request.post_data, original["intent"]["body"])
        await expect(self.page.locator("#pending-list")).to_contain_text("أعاد الخادم تعارضًا")
        self.observed["unchanged_conflict_retry"] = {"key": unchanged.request.headers["idempotency-key"],
            "body": json.loads(unchanged.request.post_data), "status": unchanged.status, "response": await unchanged.json()}
        latest = await self.query("groups", "core-snapshot", {"$group_id": group["id"]}, "/snapshot")
        self.assertEqual((latest["version"], latest["animal_ids"]), (2, [other["id"]]))
        self.page.once("dialog", lambda dialog: dialog.accept())
        await self.page.locator("#pending-list").get_by_role("button", name="إنهاء متابعة الطلب", exact=True).click()
        await expect(self.page.locator("#pending-list .pending-card")).to_have_count(0)
        async with self.page.expect_response(lambda r:r.url == endpoint and r.request.method == "POST") as reviewed:
            await self.domain("groups", "core-move", {**fields, "expected_version": "2"})
        accepted = await reviewed.value
        self.assertEqual(accepted.status, 201)
        self.assertNotEqual(accepted.request.headers["idempotency-key"], original["intent"]["key"])
        final = await self.records("/groups/" + group["id"] + "/snapshot")
        self.assertEqual((final["version"], final["total_headcount"]), (3, 2))
        self.assertEqual(set(final["animal_ids"]), {animal["id"], other["id"]})
        self.observed["reviewed_current_state"] = latest
        self.observed["explicit_new_request"] = json.loads(accepted.request.post_data)
        self.observed["final"] = final
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()

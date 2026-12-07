"""Independent browser/owner review of v8 offline and cached-read boundaries."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import unittest

from playwright.async_api import expect
from tests import test_alert_followup_v8 as owner_fixture
from tests import test_browser_application_v6 as live
from tests import test_browser_completion_v7 as completion_live
from tests import test_read_vault_v6 as vault_fixture


ROOT=Path(__file__).resolve().parents[1]


def evidence(name,value):
    directory=os.environ.get('LIVESTOCK_REVIEW_WEB_EVIDENCE_DIR')
    if directory:
        path=Path(directory);path.mkdir(parents=True,exist_ok=True)
        (path/(name+'.json')).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')


class OwnerReadPolicyReviewV8Tests(unittest.IsolatedAsyncioTestCase):
    setUpClass=classmethod(owner_fixture.AlertFollowUpV8Tests.setUpClass.__func__)
    asyncSetUp=owner_fixture.AlertFollowUpV8Tests.asyncSetUp
    request=owner_fixture.AlertFollowUpV8Tests.request
    create=owner_fixture.AlertFollowUpV8Tests.create
    animal=owner_fixture.AlertFollowUpV8Tests.animal
    observation=owner_fixture.AlertFollowUpV8Tests.observation
    case_body=owner_fixture.AlertFollowUpV8Tests.case_body

    async def test_real_owner_bool_aliases_return_visibility_and_live_viewer_is_denied(self):
        animal=await self.animal();source=await self.observation(animal)
        case=await self.create('follow-up/cases',self.case_body(animal,source))
        receipts=[]
        for alias in ('true','t','y','T','Y'):
            authorized=await self.request('tasks',query={'include_clinical':alias})
            self.assertEqual(authorized.status_code,200,authorized.text)
            data=authorized.json()
            task=next(row for row in data['items'] if row['id']==case['task_id'])
            self.assertEqual(task['visibility'],'clinical')
            self.assertNotIn('category',task)
            denied=await self.request('tasks',role='viewer',query={'include_clinical':alias})
            self.assertEqual(denied.status_code,403,denied.text)
            result=subprocess.run(['node','--input-type=module','-e',
                "import fs from 'node:fs'; import {readAllowed} from './services/web/static/read-policy.mjs';"
                "const x=JSON.parse(fs.readFileSync(0,'utf8'));"
                "process.stdout.write(JSON.stringify({allowed:readAllowed(x.path,x.value,p=>p==='herd.read')}));"],
                input=json.dumps({'path':'/tasks?include_clinical='+alias,'value':data}),text=True,
                cwd=ROOT,check=True,capture_output=True)
            admitted=json.loads(result.stdout)['allowed']
            receipts.append({'alias':alias,'owner_status':authorized.status_code,'viewer_status':denied.status_code,
                'task':task,'cached_read_allowed_without_health':admitted})
            self.assertFalse(admitted,alias)
        evidence('owner_bool_alias_and_visibility_proof',receipts)

    async def test_empty_clinical_child_collection_is_not_public_without_owner_category(self):
        animal=await self.animal();source=await self.observation(animal)
        case=await self.create('follow-up/cases',self.case_body(animal,source))
        receipts=[]
        for suffix in ('follow-up/cases/'+case['id']+'/outcomes','tasks/'+case['task_id']+'/executions'):
            authorized=await self.request(suffix)
            denied=await self.request(suffix,role='viewer')
            self.assertEqual(authorized.status_code,200,authorized.text)
            self.assertEqual(authorized.json(),{'items':[]})
            self.assertEqual(denied.status_code,403,denied.text)
            result=subprocess.run(['node','--input-type=module','-e',
                "import fs from 'node:fs'; import {readAllowed} from './services/web/static/read-policy.mjs';"
                "const x=JSON.parse(fs.readFileSync(0,'utf8'));"
                "process.stdout.write(JSON.stringify({allowed:readAllowed(x.path,x.value,p=>p==='herd.read')}));"],
                input=json.dumps({'path':'/'+suffix,'value':authorized.json()}),text=True,
                cwd=ROOT,check=True,capture_output=True)
            admitted=json.loads(result.stdout)['allowed']
            receipts.append({'path':'/'+suffix,'owner_status':200,'viewer_status':403,
                'owner_body':authorized.json(),'cached_read_allowed_without_health':admitted})
        evidence('empty_clinical_child_collection_proof',receipts)
        self.assertTrue(all(not row['cached_read_allowed_without_health'] for row in receipts),receipts)


class OfflineLedgerReviewV8Tests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=vault_fixture.ReadVaultTests.asyncSetUp
    initialize=vault_fixture.ReadVaultTests.initialize

    async def test_conflict_reload_lease_handoff_cancel_and_new_key_use_real_indexeddb(self):
        result=await self.page.evaluate('''async()=>{
            const {DurableIntentLedger,durableScope}=await import('/offline.mjs');
            const user={id:'review-owner',tenant_id:'review-tenant'},farm='review-farm',scope=durableScope(user,farm);
            let clock=100000;const options={databaseName:'review-conflict-v8',clock:()=>clock};
            let first=new DurableIntentLedger(options);await first.activate(user);
            const intent=await first.prepare(scope,'move','/api/farms/'+farm+'/groups/known-group/moves',
                {expected_version:1,animal_id:'known-animal'},'review move',[['version','1']]);
            await first.start(intent,scope);await first.conflict(intent,{code:'version_conflict',message:'Original version rejected'});
            const original=JSON.stringify(intent);first.close();
            first=new DurableIntentLedger(options);await first.activate(user);
            const restored=first.list(scope)[0];
            const checks={restored_state:restored.state,restored_same_intent:JSON.stringify(restored.intent)===original,
                restored_code:restored.conflict.code};
            await first.start(restored.intent,scope);
            const second=new DurableIntentLedger(options);await second.activate(user);
            try{await second.start(restored.intent,scope);checks.concurrent_start_rejected=false;}catch{checks.concurrent_start_rejected=true;}
            try{await second.cancel(restored.intent);checks.active_cancel_rejected=false;}catch{checks.active_cancel_rejected=true;}
            clock+=45001;await second.start(restored.intent,scope);
            try{await first.conflict(restored.intent,{code:'late'});checks.late_previous_owner_rejected=false;}catch{checks.late_previous_owner_rejected=true;}
            await second.conflict(restored.intent,{code:'version_conflict',message:'Same original operation rejected'});
            checks.retry_key=second.list(scope)[0].intent.key;checks.original_key=intent.key;
            checks.retry_body=second.list(scope)[0].intent.body;checks.original_body=intent.body;
            await second.cancel(restored.intent);checks.pending_after_cancel=second.list(scope).length;
            const corrected=await second.prepare(scope,'move','/api/farms/'+farm+'/groups/known-group/moves',
                {expected_version:2,animal_id:'known-animal'},'review corrected move');
            checks.corrected_new_key=corrected.key!==intent.key;
            checks.corrected_version=JSON.parse(corrected.body).expected_version;
            await first.refresh();checks.other_tab_sees_only_corrected=first.list(scope).length===1&&first.list(scope)[0].intent.key===corrected.key;
            const other=new DurableIntentLedger(options);await other.activate({id:'another-owner',tenant_id:user.tenant_id});
            checks.other_account_pending=other.all().length;other.close();first.close();second.close();return checks;
        }''')
        evidence('indexeddb_conflict_lease_cancel_review',result)
        self.assertEqual(result['restored_state'],'conflict')
        self.assertEqual(result['restored_code'],'version_conflict')
        for key in ('restored_same_intent','concurrent_start_rejected','active_cancel_rejected',
                    'late_previous_owner_rejected','corrected_new_key','other_tab_sees_only_corrected'):
            self.assertTrue(result[key],key)
        self.assertEqual(result['retry_key'],result['original_key'])
        self.assertEqual(result['retry_body'],result['original_body'])
        self.assertEqual(result['pending_after_cancel'],0)
        self.assertEqual(result['other_account_pending'],0)
        self.assertEqual(result['corrected_version'],2)

    async def test_stale_vault_writer_and_refresh_grant_cannot_clear_changed_authority(self):
        await self.page.evaluate('''async()=>{
            const {ReadVault}=await import('/read-vault.mjs');
            const owner=structuredClone(snap);owner.farms[0].permissions=['herd.read','health.read'];
            owner.farmData['farm-sensitive'].collections['/health/records']={items:[{id:'review-private-health',farm_id:'farm-sensitive'}]};
            const viewer=structuredClone(owner);viewer.farms[0].role='viewer';viewer.farms[0].permissions=['herd.read'];
            delete viewer.farmData['farm-sensitive'].collections['/health/records'];
            window.reviewOwner=owner;window.reviewViewer=viewer;
            window.reviewSession=copy=>({user:copy.verifiedUser,farms:copy.farms});
            window.reviewCurrent=new ReadVault();
            await reviewCurrent.noteVerifiedSession(reviewSession(owner));await reviewCurrent.setup('farm-owner',phrase,owner);
        }''')
        tab=await self.context.new_page();await tab.goto(self.url);await self.initialize(tab)
        await tab.evaluate('''async()=>{
            const {ReadVault}=await import('/read-vault.mjs');window.reviewStale=new ReadVault();
            window.reviewOriginal=await reviewStale.unlock('farm-owner',phrase);
            window.reviewSanitized=structuredClone(reviewOriginal);reviewSanitized.farms[0].role='viewer';
            reviewSanitized.farms[0].permissions=['herd.read'];delete reviewSanitized.farmData['farm-sensitive'].collections['/health/records'];
            window.reviewSession=copy=>({user:copy.verifiedUser,farms:copy.farms});window.reviewChecks={};
        }''')
        await self.page.evaluate('reviewCurrent.noteVerifiedSession(reviewSession(reviewViewer))')
        await tab.evaluate('''async()=>{
            const {ReadVault}=await import('/read-vault.mjs');const checks=reviewChecks;
            try{await reviewStale.save(reviewOriginal);checks.stale_owner_save_rejected=false;}catch{checks.stale_owner_save_rejected=true;}
            try{await (new ReadVault()).unlock('farm-owner',phrase);checks.old_offline_unlock_rejected=false;}catch{checks.old_offline_unlock_rejected=true;}
        }''')
        await self.page.evaluate('reviewCurrent.noteVerifiedSession(reviewSession(reviewOwner))')
        await tab.evaluate('''async()=>{try{await reviewStale.save(reviewOriginal);reviewChecks.reappearing_hash_does_not_clear_sticky_revoke=false;}
            catch{reviewChecks.reappearing_hash_does_not_clear_sticky_revoke=true;}}''')
        await self.page.evaluate('reviewCurrent.noteVerifiedSession(reviewSession(reviewViewer))')
        await tab.evaluate('''async()=>{const {ReadVault}=await import('/read-vault.mjs');window.reviewGrant=new ReadVault();
            await reviewGrant.unlockVerified(reviewSession(reviewSanitized),phrase);}''')
        await self.page.evaluate('''async()=>{await reviewCurrent.noteVerifiedSession(reviewSession(reviewOwner));
            await reviewCurrent.noteVerifiedSession(reviewSession(reviewViewer));}''')
        result=await tab.evaluate('''async()=>{
            const {ReadVault}=await import('/read-vault.mjs');const checks=reviewChecks;
            try{await reviewGrant.save(reviewSanitized);checks.stale_refresh_version_rejected=false;}catch{checks.stale_refresh_version_rejected=true;}
            const fresh=new ReadVault();const previous=await fresh.unlockVerified(reviewSession(reviewSanitized),phrase);
            checks.ciphertext_was_preserved=previous.farmData['farm-sensitive'].collections['/health/records'].items[0].id==='review-private-health';
            await fresh.save(reviewSanitized);fresh.lock();
            const final=await fresh.unlock('farm-owner',phrase);
            checks.current_role=final.farms[0].role;
            checks.private_removed=!Object.hasOwn(final.farmData['farm-sensitive'].collections,'/health/records');
            checks.general_retained=final.farmData['farm-sensitive'].collections['/milk/observations'].items[0].quantity==='2.5';
            reviewStale.lock();reviewGrant.lock();fresh.lock();return checks;
        }''')
        await self.page.evaluate('reviewCurrent.lock()')
        result['two_real_browser_pages']=len(self.context.pages)==2
        evidence('stale_vault_writer_authority_versions',result)
        self.assertEqual(result['current_role'],'viewer')
        for key,value in result.items():
            if key!='current_role':self.assertTrue(value,key)


class KnownRevocationVaultReviewV8Tests(unittest.IsolatedAsyncioTestCase):
    setUpClass=classmethod(live.BrowserApplicationTests.setUpClass.__func__)
    stop_stack=classmethod(live.BrowserApplicationTests.stop_stack.__func__)
    asyncSetUp=live.BrowserApplicationTests.asyncSetUp
    login=live.BrowserApplicationTests.login
    records=live.BrowserApplicationTests.records
    add_animal=live.BrowserApplicationTests.add_animal
    command=completion_live.BrowserCompletionTests.command

    async def test_known_online_revocation_cannot_be_undone_by_cold_offline_unlock(self):
        animal=await self.add_animal('review-cold-vault-revocation')
        private=await self.command('/health/records',{'animal_id':animal['id'],'kind':'observation',
            'occurred_at':'2026-12-01T08:00:00Z','source':'review private source',
            'description':'REVIEW_PRIVATE_AFTER_KNOWN_REVOCATION'})
        general=await self.command('/tasks',{'title':'REVIEW_GENERAL_RETAINED','due_at':'2026-12-01T12:00:00Z',
            'source':'review general source'})
        phrase='independent known revocation phrase'
        await self.page.evaluate('''async ([farm,phrase])=>{
            const {ReadVault}=await import('/static/read-vault.mjs');const vault=new ReadVault();
            const session=await (await fetch('/api/session')).json();
            const suffix='/health/records?limit=50&offset=0';
            const response=await fetch('/api/farms/'+farm+suffix);if(!response.ok)throw Error('Owner read failed');
            const generalSuffix='/tasks?limit=50&offset=0';
            const general=await fetch('/api/farms/'+farm+generalSuffix);if(!general.ok)throw Error('General owner read failed');
            await vault.setup(session.user.username,phrase,{verifiedUser:session.user,farms:session.farms,
                verified_at:new Date().toISOString(),farmData:{[farm]:{collections:{[suffix]:await response.json(),
                    [generalSuffix]:await general.json()}}}});
            vault.lock();
        }''',[self.owner['farm_id'],phrase])
        try:
            with sqlite3.connect(self.state/'access.sqlite3') as con:
                con.execute("UPDATE memberships SET role='viewer' WHERE farm_id=? AND user_id=?",
                            (self.owner['farm_id'],self.owner['actor_id']))
            await self.page.reload();await self.page.locator('#app-shell').wait_for(state='visible')
            await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
            verified=await (await self.context.request.get(self.url+'/api/session')).json()
            self.assertNotIn('health.read',verified['farms'][0]['permissions'])
            live_denial=await self.context.request.get(self.url+'/api/farms/'+self.owner['farm_id']+'/health/records')
            self.assertEqual(live_denial.status,403)
            await self.page.locator('#logout').click();await self.page.locator('#login-panel').wait_for(state='visible')
            await self.context.set_offline(True)
            await self.page.locator('#offline-access summary').click()
            await self.page.locator('#offline-username').fill('browser-owner')
            await self.page.locator('#offline-passphrase').fill(phrase)
            await self.page.locator('#offline-unlock-form button[type=submit]').click()
            await self.page.wait_for_function("()=>!document.querySelector('#app-shell').hidden||!document.querySelector('#offline-unlock-error').hidden")
            reopened=await self.page.locator('#app-shell').is_visible()
            visible_private=False
            if reopened:
                await self.page.locator('[data-page="records"]').click()
                panel=self.page.locator('#page-records')
                options=await panel.locator('[data-collection-select] option').evaluate_all('(rows)=>rows.map(row=>({value:row.value,label:row.textContent}))')
                health=next((option for option in options if option['value']=='core-health-list'),None)
                if health:
                    await panel.locator('[data-collection-select]').select_option(health['value'])
                    await panel.locator('form button[type=submit]').click()
                    await self.page.wait_for_function("""()=>{const result=document.querySelector('#page-records .domain-result');
                        return result&&result.textContent.trim()&&!result.querySelector('.loading-state');}""")
                    visible_private='REVIEW_PRIVATE_AFTER_KNOWN_REVOCATION' in await panel.inner_text()
            result={'live_role':'viewer','live_health_status':live_denial.status,'reopened_offline':reopened,
                'private_record_id':private['id'],'private_content_visible':visible_private,
                'farm_role_after_unlock':await self.page.locator('#farm-role').inner_text() if reopened else None,
                'unlock_error':await self.page.locator('#offline-unlock-error').inner_text()}
            evidence('known_revocation_cold_offline_unlock',result)
            self.assertFalse(visible_private,'An already known online revocation must survive offline unlock of the older vault')
            self.assertFalse(reopened,'Changed known authority requires verified online unlock before older data is opened offline')

            # A denied cold unlock must preserve the encrypted data for an
            # explicit verified online refresh, including still-authorized reads.
            await self.context.set_offline(False)
            await self.login('browser-owner')
            await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
            await self.page.locator('#open-vault').click()
            await self.page.locator('#vault-action').select_option('unlock')
            await self.page.locator('#vault-passphrase').fill(phrase)
            await self.page.locator('#vault-form button[type=submit]').click()
            await self.page.locator('#vault-dialog').wait_for(state='hidden',timeout=8000)
            sanitized=await self.page.evaluate('''async ([farm,phrase])=>{
                const {ReadVault}=await import('/static/read-vault.mjs');const vault=new ReadVault();
                const snapshot=await vault.unlock('browser-owner',phrase);vault.lock();
                return {collections:snapshot.farmData[farm].collections,
                    permissions:snapshot.farms.find(row=>row.id===farm).permissions};
            }''',[self.owner['farm_id'],phrase])
            self.assertNotIn('health.read',sanitized['permissions'])
            self.assertNotIn('/health/records?limit=50&offset=0',sanitized['collections'])
            self.assertEqual(sanitized['collections']['/tasks?limit=50&offset=0']['items'][0]['id'],general['id'])
            await self.page.locator('#logout').click();await self.page.locator('#login-panel').wait_for(state='visible')
            await self.context.set_offline(True)
            await self.page.locator('#offline-username').fill('browser-owner')
            await self.page.locator('#offline-passphrase').fill(phrase)
            await self.page.locator('#offline-unlock-form button[type=submit]').click()
            await self.page.locator('#app-shell').wait_for(state='visible')
            await self.page.locator('[data-page="grazing"]').click()
            panel=self.page.locator('#page-grazing')
            await panel.locator('[data-collection-select]').select_option('core-tasks')
            await panel.locator('form button[type=submit]').click()
            await expect(panel.locator('.domain-result')).to_contain_text('REVIEW_GENERAL_RETAINED')
            result.update(online_sanitization_completed=True,private_collection_removed=True,
                general_task_retained=general['id'],general_task_visible_offline=True)
            evidence('known_revocation_cold_offline_unlock_green',result)
        finally:
            await self.context.set_offline(False)
            with sqlite3.connect(self.state/'access.sqlite3') as con:
                con.execute("UPDATE memberships SET role='owner' WHERE farm_id=? AND user_id=?",
                            (self.owner['farm_id'],self.owner['actor_id']))


if __name__=='__main__':unittest.main()

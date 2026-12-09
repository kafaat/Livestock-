"""Browser-to-BFF-to-owning-service acceptance against six native HTTP processes."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from playwright.async_api import async_playwright

ROOT=Path(__file__).resolve().parents[1]


class BrowserApplicationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        from cli import administer,parser
        from runtime import DEFAULT_PORTS
        cls.temporary=tempfile.TemporaryDirectory(prefix='livestock-browser-v6-')
        cls.root=Path(cls.temporary.name);cls.state=cls.root/'state';cls.state.mkdir()
        cls.password='Synthetic browser fixture password 27!'
        secret=cls.root/'fixture-password';secret.write_text(cls.password);secret.chmod(0o600)
        cls.owner=administer(parser().parse_args(['bootstrap','--db',str(cls.state/'access.sqlite3'),
            '--username','browser-owner','--password-file',str(secret),'--tenant-name','مؤسسة اختبار محلي','--farm-name','مزرعة القبول']))
        cls.accountant=administer(parser().parse_args(['provision','--db',str(cls.state/'access.sqlite3'),
            '--username','browser-accountant','--password-file',str(secret),'--display-name','محاسب الاختبار',
            '--tenant-id',cls.owner['tenant_id'],'--farm-id',cls.owner['farm_id'],'--role','accountant']))
        with ExitStack() as held:
            cls.ports={}
            for name in DEFAULT_PORTS:
                sock=held.enter_context(socket.socket());sock.bind(('127.0.0.1',0));cls.ports[name]=sock.getsockname()[1]
        cls.logs=cls.root/'logs'
        command=[sys.executable,'-B','-m','cli','serve','--state-dir',str(cls.state),'--log-dir',str(cls.logs),'--ready-timeout','40','--duration','600']
        for name,port in cls.ports.items():command.extend(['--'+name+'-port',str(port)])
        env={k:os.environ[k] for k in ('PATH','LANG','LC_ALL') if k in os.environ}
        cls.process=subprocess.Popen(command,cwd=ROOT,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        cls.addClassCleanup(cls.stop_stack)
        deadline=time.monotonic()+45;record={}
        while time.monotonic()<deadline and cls.process.poll() is None:
            paths=list(cls.logs.glob('*/process-state.json'))
            if paths:
                try:record=json.loads(paths[0].read_text())
                except ValueError:pass
            if record.get('event')=='ready':break
            time.sleep(.1)
        if record.get('event')!='ready':raise RuntimeError('Native browser stack failed readiness: '+str(record))
        cls.url=f'http://127.0.0.1:{cls.ports["web"]}'

    @classmethod
    def stop_stack(cls):
        if cls.process.poll() is None:cls.process.terminate()
        cls.process.communicate(timeout=20)
        cls.temporary.cleanup()

    async def asyncSetUp(self):
        self.pw=await async_playwright().start();self.addAsyncCleanup(self.pw.stop)
        self.browser=await self.pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_BIN','/usr/bin/chromium'),headless=True,args=['--no-sandbox'])
        self.addAsyncCleanup(self.browser.close)
        self.context=await self.browser.new_context(viewport={'width':1360,'height':1000},timezone_id='UTC')
        self.page=await self.context.new_page();self.errors=[]
        self.page.on('pageerror',lambda error:self.errors.append(str(error)))
        await self.page.goto(self.url)
        await self.login('browser-owner')

    async def login(self,username):
        await self.page.locator('#username').fill(username);await self.page.locator('#password').fill(self.password)
        await self.page.locator('#login-submit').click();await self.page.locator('#app-shell').wait_for(state='visible')
        await self.page.wait_for_function("()=>document.querySelector('#open-animal').disabled===false||document.querySelector('#open-animal').hidden")

    async def records(self,suffix):
        response=await self.context.request.get(self.url+'/api/farms/'+self.owner['farm_id']+suffix)
        self.assertEqual(response.status,200,await response.text())
        return await response.json()

    async def add_animal(self,tag='',species='goat',sex='female'):
        await self.page.locator('[data-page="herd"]').click()
        await self.page.locator('#open-animal').click()
        await self.page.locator('#animal-tag').fill(tag)
        await self.page.locator('#animal-species').select_option(species)
        await self.page.locator('#animal-sex').select_option(sex)
        await self.page.locator('#animal-form button[type=submit]').click()
        await self.page.locator('#animal-dialog').wait_for(state='hidden')
        await self.page.wait_for_function("()=>document.querySelector('#mutation-progress').hidden")
        if tag:return next(a for a in (await self.records('/animals'))['items'] if a['tag']==tag)
        return next(a for a in reversed((await self.records('/animals'))['items']) if a['tag'] is None)

    async def domain(self,page,action,fields):
        await self.page.locator(f'[data-page="{page}"]').click()
        await self.page.locator(f'[data-action="{action}"]').click()
        dialog=self.page.locator('#domain-dialog');await dialog.wait_for(state='visible')
        for name,value in fields.items():
            control=dialog.locator(f'[name="{name}"]')
            if await control.evaluate('(x)=>x.tagName')=='SELECT':await control.select_option(value)
            else:
                # Chromium normalizes an all-zero seconds suffix in this control.
                if (await control.get_attribute('type')=='datetime-local' and value.endswith(':00')
                        and len(value.rsplit('T',1)[-1].split(':'))==3):value=value[:-3]
                await control.fill(value)
        await dialog.locator('button[type=submit]').click()
        try:await dialog.wait_for(state='hidden',timeout=8000)
        except Exception as error:raise AssertionError(await dialog.inner_text()) from error

    async def test_structured_core_tracking_finance_and_binary_evidence_roundtrip(self):
        animal=await self.add_animal()
        self.assertEqual(animal['birth'],{'mode':'unknown'})
        await self.domain('groups','core-group',{'name':'قبول جماعي','species':'goat','effective_at':'2026-12-01T00:00:00','counted_headcount':'0'})
        group=next(g for g in (await self.records('/groups'))['items'] if g['name']=='قبول جماعي')
        self.assertEqual(group['counted_headcount'],0)
        await self.domain('tracking','tracking-device',{'name':'طوق إدخال محلي','external_id':'browser-device-one','provider':'manual',
            'qualified_species':['goat'],'source_reference':'قياس اختباري'})
        device=next(d for d in (await self.records('/devices'))['items'] if d['external_id']=='browser-device-one')
        await self.domain('tracking','tracking-assignment',{'device_id':device['id'],'animal_id':animal['id'],
            'effective_from':'2026-12-01T00:00:00','expected_version':'1','reason':'تخصيص موثق'})
        await self.domain('tracking','tracking-import',{'provider_event_id':'browser-position-one','device_id':device['id'],
            'observed_at':'2026-12-06T09:00:00','kind':'position','latitude':'15.4','longitude':'44.1'})
        points=(await self.records('/map'))['items'];point=next(p for p in points if p['animal_id']==animal['id'])
        self.assertEqual(point['status'],'stale');self.assertIsNone(point['accuracy_m']);self.assertEqual(point['motion_state'],'unknown')
        await self.domain('finance','finance-record',{'kind':'invoice','reference':'browser-invoice','currency':'SAR','amount':'١٠٠٫٠١',
            'occurred_at':'2026-12-06T09:00:00','species':'goat','activity':'dairy'})
        financial=(await self.records('/financial-records'))['items'];invoice=next(r for r in financial if r['reference']=='browser-invoice')
        self.assertEqual(invoice['amount'],'100.01')
        await self.page.locator('[data-page="evidence"]').click();await self.page.locator('[data-action="core-attachment"]').click()
        await self.page.locator('#domain-dialog [name="resource_type"]').select_option('animal')
        await self.page.locator('#domain-dialog [name="resource_id"]').fill(animal['id'])
        await self.page.locator('#domain-dialog [type="file"]').set_input_files({'name':'field-note.txt','mimeType':'text/plain','buffer':'دليل المزرعة'.encode()})
        await self.page.locator('#domain-dialog button[type=submit]').click();await self.page.locator('#domain-dialog').wait_for(state='hidden')
        files=(await self.records('/attachments'))['items'];attachment=next(r for r in files if r['resource_id']==animal['id'])
        binary=await self.context.request.get(self.url+'/api/farms/'+self.owner['farm_id']+'/attachments/'+attachment['id'])
        self.assertEqual(binary.status,200);self.assertEqual(await binary.body(),'دليل المزرعة'.encode())
        await self.page.set_viewport_size({'width':390,'height':844});await self.page.locator('[data-page="tracking"]').click()
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1'))
        self.assertEqual(self.errors,[])

    async def test_offline_unsent_operation_survives_reload_then_records_once(self):
        await self.page.locator('#open-animal').click();await self.page.locator('#animal-tag').fill('offline-browser-animal')
        await self.page.locator('#animal-species').select_option('sheep')
        await self.context.set_offline(True)
        await self.page.locator('#animal-form button[type=submit]').click();await self.page.locator('#animal-dialog').wait_for(state='hidden')
        self.assertIn('لم يبدأ إرساله',await self.page.locator('#pending-list').inner_text())
        await self.context.set_offline(False);await self.page.reload();await self.page.locator('#app-shell').wait_for(state='visible')
        await self.page.locator('#pending-list button').filter(has_text='إعادة المحاولة نفسها').click()
        await self.page.locator('#pending-requests').wait_for(state='hidden')
        animals=(await self.records('/animals'))['items']
        self.assertEqual(sum(a['tag']=='offline-browser-animal' for a in animals),1)
        self.assertEqual(self.errors,[])

    async def test_lost_reply_after_native_commit_reloads_original_intent_without_duplicate(self):
        captured=[]
        async def lose(route):
            if route.request.method=='POST':
                reply=await route.fetch();self.assertEqual(reply.status,201);captured.append(route.request.headers['idempotency-key']);await route.abort('connectionreset')
            else:await route.continue_()
        path=self.url+'/api/farms/'+self.owner['farm_id']+'/animals'
        await self.page.route(path,lose)
        await self.page.locator('#open-animal').click();await self.page.locator('#animal-tag').fill('lost-reply-browser-animal')
        await self.page.locator('#animal-form button[type=submit]').click();await self.page.locator('#animal-dialog').wait_for(state='hidden')
        await self.page.unroute(path,lose);await self.page.reload();await self.page.locator('#app-shell').wait_for(state='visible')
        async def replay(route):
            if route.request.method=='POST':captured.append(route.request.headers['idempotency-key'])
            await route.continue_()
        await self.page.route(path,replay)
        await self.page.locator('#pending-list button').filter(has_text='إعادة المحاولة نفسها').click()
        await self.page.locator('#pending-requests').wait_for(state='hidden')
        self.assertEqual(len(captured),2);self.assertEqual(captured[0],captured[1])
        self.assertEqual(sum(a['tag']=='lost-reply-browser-animal' for a in (await self.records('/animals'))['items']),1)

    async def test_accountant_interface_and_api_enforce_real_permission(self):
        await self.page.locator('#logout').click();await self.page.locator('#login-panel').wait_for(state='visible')
        await self.login('browser-accountant');self.assertTrue(await self.page.locator('#open-animal').is_hidden())
        await self.page.locator('[data-page="finance"]').click();self.assertTrue(await self.page.locator('[data-action="finance-record"]').is_visible())
        session=await (await self.context.request.get(self.url+'/api/session')).json()
        response=await self.context.request.post(self.url+'/api/farms/'+self.owner['farm_id']+'/animals',
            headers={'Origin':self.url,'X-CSRF-Token':session['csrf_token'],'Idempotency-Key':'forbidden-ui-fixture'},
            data={'species':'goat','sex':'unknown','birth':{'mode':'unknown'},'breed':None,'dam_id':None,'sire_id':None})
        self.assertEqual(response.status,403,await response.text())
        self.assertEqual(self.errors,[])


if __name__=='__main__':unittest.main()

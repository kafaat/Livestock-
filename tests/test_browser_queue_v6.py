"""Real Chromium + IndexedDB witnesses (no mocked storage engine)."""
import functools
import http.server
import os
from pathlib import Path
import threading
import unittest
from playwright.async_api import async_playwright

ROOT=Path(__file__).resolve().parents[1]


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self,*args):pass


class BrowserQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertTrue((ROOT/'services/web/static/offline.mjs').exists(),'Durable IndexedDB mutation queue missing')
        self.server=http.server.ThreadingHTTPServer(('127.0.0.1',0),functools.partial(QuietHandler,directory=str(ROOT/'services/web/static')))
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.pw=await async_playwright().start()
        self.browser=await self.pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_BIN','/usr/bin/chromium'),headless=True,args=['--no-sandbox'])
        self.context=await self.browser.new_context(timezone_id="UTC");self.page=await self.context.new_page()
        self.url=f'http://127.0.0.1:{self.server.server_port}/'
        await self.page.goto(self.url)

    async def asyncTearDown(self):
        if hasattr(self,'browser'):await self.browser.close()
        if hasattr(self,'pw'):await self.pw.stop()
        if hasattr(self,'server'):self.server.shutdown();self.server.server_close();self.thread.join(2)

    async def init(self,page,actor='user-a'):
        await page.evaluate('''async actor=>{
          const m=await import('/offline.mjs');window.queue=new m.DurableIntentLedger();
          await queue.activate({id:actor,tenant_id:'tenant-a'});window.scope=m.durableScope({id:actor,tenant_id:'tenant-a'},'farm-a');
        }''',actor)

    async def test_exact_intent_survives_reload_and_is_retried_with_original_key_and_body(self):
        await self.init(self.page)
        original=await self.page.evaluate('''async()=>{
          const i=await queue.prepare(scope,'weight:a','/api/farms/farm-a/animals/a/weights',
             {quantity:'0.100001',unit:'kg',observed_at:'2026-12-07T10:00:00Z'},'وزن');
          await queue.start(i,scope);await queue.uncertain(i);return {key:i.key,body:i.body};
        }''')
        await self.page.reload();await self.init(self.page)
        restored=await self.page.evaluate('''async()=>{const i=queue.list(scope)[0].intent;await queue.start(i,scope);return {key:i.key,body:i.body};}''')
        self.assertEqual(restored,original)
        await self.page.evaluate('async()=>{await queue.complete(queue.list(scope)[0].intent,{id:"durable-receipt"});}')
        await self.page.reload();await self.init(self.page)
        self.assertEqual(await self.page.evaluate('queue.list(scope).length'),0)

    async def test_two_tabs_cannot_claim_one_pending_intent_and_other_user_cannot_see_it(self):
        await self.init(self.page)
        await self.page.evaluate('''async()=>{const i=await queue.prepare(scope,'animal','/api/farms/farm-a/animals',{species:'goat'},'حيوان');await queue.start(i,scope);}''')
        second=await self.context.new_page();await second.goto(self.url);await self.init(second)
        blocked=await second.evaluate('''async()=>{try{await queue.start(queue.list(scope)[0].intent,scope);return false;}catch(e){return e.name==='IntentConflictError';}}''')
        self.assertTrue(blocked)
        await self.init(second,'user-other')
        self.assertEqual(await second.evaluate('queue.all().length'),0)

    async def test_logout_keeps_queue_and_never_stores_credentials(self):
        await self.init(self.page)
        await self.page.evaluate('''async()=>{await queue.prepare(scope,'group','/api/farms/farm-a/groups',{name:'مجموعة'},'مجموعة');queue.deactivate();}''')
        self.assertEqual(await self.page.evaluate('queue.all().length'),0)
        await self.init(self.page)
        self.assertEqual(await self.page.evaluate('queue.list(scope).length'),1)
        stored=await self.page.evaluate('''async()=>await new Promise((ok,bad)=>{
          const r=indexedDB.open('livestock-operations-v6');r.onsuccess=()=>{const db=r.result;
          const q=db.transaction('operations').objectStore('operations').getAll();q.onsuccess=()=>{ok(q.result);db.close()};q.onerror=()=>bad(q.error);};r.onerror=()=>bad(r.error);})''')
        self.assertNotIn('csrf',str(stored).lower());self.assertNotIn('token',str(stored).lower());self.assertNotIn('password',str(stored).lower())


if __name__=='__main__':unittest.main()

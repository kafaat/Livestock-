"""Real Chromium WebCrypto + IndexedDB witnesses for the explicit offline read vault."""
import functools
from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
import os
from pathlib import Path
import threading
import unittest

from playwright.async_api import async_playwright


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self,*args):
        pass


class ReadVaultTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        static=Path(__file__).resolve().parents[1]/"services/web/static"
        self.assertTrue((static/"read-vault.mjs").is_file(),"Offline read vault is missing")
        self.server=ThreadingHTTPServer(("127.0.0.1",0),functools.partial(QuietHandler,directory=static))
        thread=threading.Thread(target=self.server.serve_forever,daemon=True);thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        engine=await async_playwright().start()
        self.addAsyncCleanup(engine.stop)
        self.browser=await engine.chromium.launch(executable_path=os.environ.get("CHROMIUM_BIN","/usr/bin/chromium"),
                                                  headless=True,args=["--no-sandbox"])
        self.addAsyncCleanup(self.browser.close)
        self.context=await self.browser.new_context(timezone_id="UTC")
        self.page=await self.context.new_page()
        self.url=f"http://127.0.0.1:{self.server.server_port}/"
        await self.page.goto(self.url)
        await self.initialize(self.page)

    async def initialize(self,page):
        await page.evaluate("""async()=>{
          const {ReadVault}=await import('/read-vault.mjs');window.vault=new ReadVault();
          window.snap={verifiedUser:{id:'subject-unique',tenant_id:'tenant-sensitive',username:'farm-owner',display_name:'اسم خاص'},
            farms:[{id:'farm-sensitive',name:'مزرعة خاصة',role:'owner'}],verified_at:'2026-12-07T10:00:00Z',
            farmData:{'farm-sensitive':{animals:[{id:'animal-private',tag:'ملاحظة خاصة',farm_id:'farm-sensitive'}],
            lots:[],issues:[],groups:[],costs:[],collections:{'/milk/observations':{items:[{farm_id:'farm-sensitive',quantity:'2.5'}]}}}}};
          window.phrase='synthetic local test phrase';
        }""")

    async def test_cold_reload_requires_local_passphrase_and_persisted_bytes_hide_business_data(self):
        await self.page.evaluate("vault.setup('farm-owner',phrase,snap)")
        await self.page.reload();await self.initialize(self.page)
        raw=await self.page.evaluate("""async()=>await new Promise((resolve,reject)=>{
          const r=indexedDB.open('livestock-read-vault-v1');r.onerror=()=>reject(r.error);r.onsuccess=()=>{
            const db=r.result,tx=db.transaction('vaults'); const get=tx.objectStore('vaults').getAll();
            get.onsuccess=()=>{const row=get.result[0];resolve({keys:Object.keys(row),text:JSON.stringify(row),
                     bytes:row.ciphertext.byteLength});db.close();};
          }})""")
        self.assertGreater(raw["bytes"],100)
        for hidden in ("ملاحظة خاصة","مزرعة خاصة","farm-owner","farm-sensitive","tenant-sensitive","animal-private","synthetic local test phrase"):
            self.assertNotIn(hidden,raw["text"])
        await self.context.set_offline(True)
        for user,phrase in (("other-person","synthetic local test phrase"),("farm-owner","incorrect passphrase")):
            rejected=await self.page.evaluate("async ([u,p])=>{try{await vault.unlock(u,p);return false;}catch{return true;}}",[user,phrase])
            self.assertTrue(rejected)
        result=await self.page.evaluate("vault.unlock('farm-owner',phrase)")
        self.assertEqual(result["farmData"]["farm-sensitive"]["animals"][0]["id"],"animal-private")
        self.assertEqual(result["farmData"]["farm-sensitive"]["collections"]["/milk/observations"]["items"][0]["quantity"],"2.5")
        await self.page.evaluate("vault.lock()")
        self.assertTrue(await self.page.evaluate("async()=>{try{await vault.save(snap);return false;}catch{return true;}}"))

    async def test_stale_tab_cannot_overwrite_and_invalidated_snapshot_cannot_change_identity(self):
        await self.page.evaluate("vault.setup('farm-owner',phrase,snap)")
        tab=await self.context.new_page();await tab.goto(self.url);await self.initialize(tab)
        await tab.evaluate("vault.unlock('farm-owner',phrase)")
        await self.page.evaluate("""async()=>{snap.farmData['farm-sensitive'].animals[0].tag='newer';
                                             await vault.save(snap);}""")
        self.assertTrue(await tab.evaluate("async()=>{try{await vault.save(snap);return false;}catch{return true;}}"))
        rejected=await self.page.evaluate("""async()=>{const cases=[{...snap,csrf_token:'no'},
          {...snap,verifiedUser:{...snap.verifiedUser,id:'another-actor'}},
          {...snap,farmData:{'unlisted-farm':{animals:[]}}},
          {...snap,farmData:{'farm-sensitive':{animals:[{farm_id:'another-farm'}]}}},
          ...[['/milk/observations',{farm_id:'another-farm'}],['/tasks',{csrf_token:'no'}],['/api/session',{}],
              ['/tasks?access_token=sensitive',{}]].map(([key,data])=>({...snap,farmData:{'farm-sensitive':{collections:{[key]:data}}}}))];
          return await Promise.all(cases.map(async record=>{try{await vault.save(record);return false;}catch{return true;}}));}""")
        self.assertEqual(rejected,[True]*8)
        self.assertTrue(await tab.evaluate("async()=>{try{await vault.setup('farm-owner',phrase,snap);return false;}catch{return true;}}"))
        row=await tab.evaluate("vault.unlock('farm-owner',phrase)")
        self.assertEqual(row["farmData"]["farm-sensitive"]["animals"][0]["tag"],"newer")

    async def test_corrupted_ciphertext_fails_authentication_without_erasing_record(self):
        await self.page.evaluate("vault.setup('farm-owner',phrase,snap)")
        await self.page.evaluate("""async()=>{vault.lock();await new Promise((resolve,reject)=>{
          const r=indexedDB.open('livestock-read-vault-v1');r.onsuccess=()=>{
            const db=r.result,tx=db.transaction('vaults','readwrite'),store=tx.objectStore('vaults'),get=store.getAll();
            get.onsuccess=()=>{const row=get.result[0];const changed=new Uint8Array(row.ciphertext);changed[0]^=1;
              row.ciphertext=changed.buffer;store.put(row);};
            tx.oncomplete=()=>{db.close();resolve();};tx.onabort=()=>reject(tx.error);};});}""")
        self.assertTrue(await self.page.evaluate("async()=>{try{await vault.unlock('farm-owner',phrase);return false;}catch{return true;}}"))

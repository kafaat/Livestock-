"""Preservation of a scoped collection when a returning user refreshes an existing vault online."""
import sqlite3
import unittest
from uuid import uuid4

from tests import test_browser_application_v6 as live


class OfflineBindingTests(unittest.IsolatedAsyncioTestCase):
    setUpClass=classmethod(live.BrowserApplicationTests.setUpClass.__func__)
    stop_stack=classmethod(live.BrowserApplicationTests.stop_stack.__func__)
    asyncSetUp=live.BrowserApplicationTests.asyncSetUp
    login=live.BrowserApplicationTests.login

    async def test_online_reopen_preserves_previously_read_collection_with_current_authority(self):
        farm=self.owner['farm_id']
        phrase='local portable read copy phrase'
        retained,removed,clinical=(str(uuid4()) for _ in range(3))
        # Admin fixtures provide genuine pre-change access to all three farms.
        with sqlite3.connect(self.state/'access.sqlite3') as con:
            for other in (retained,removed,clinical):
                con.execute("INSERT INTO farms (id,tenant_id,name) VALUES (?,?,?)",(other,self.owner['tenant_id'],"Additional farm"))
                con.execute("INSERT INTO memberships (tenant_id,farm_id,user_id,role) VALUES (?,?,?,?)",
                            (self.owner['tenant_id'],other,self.owner['actor_id'],'owner'))
        await self.page.evaluate("""async ([farm,retained,removed,clinical,phrase])=>{
            const {ReadVault}=await import('/static/read-vault.mjs');
            const vault=new ReadVault();
            const session=await (await fetch('/api/session')).json();
            await vault.noteVerifiedSession(session);
            const farmData={};
            for(const current of [farm,retained,removed,clinical]){
                const collections={};farmData[current]={collections};
                for(const suffix of ['/milk/observations','/health/records','/material-reconciliations','/sharing/grants']){
                    const response=await fetch('/api/farms/'+current+suffix);
                    if(!response.ok)throw Error('Failed to obtain an authorized collection');
                    collections[suffix]=await response.json();
                }
            }
            const snapshot={verifiedUser:session.user,farms:session.farms,verified_at:new Date().toISOString(),farmData};
            await vault.setup(session.user.username,phrase,snapshot);
            vault.lock();
        }""",[farm,retained,removed,clinical,phrase])
        with sqlite3.connect(self.state/'access.sqlite3') as con:
            con.execute("UPDATE memberships SET active=0 WHERE user_id=? AND farm_id=?",(self.owner['actor_id'],removed))
            con.execute("UPDATE memberships SET role='viewer' WHERE user_id=? AND farm_id=?",(self.owner['actor_id'],farm))
            con.execute("UPDATE memberships SET role='viewer' WHERE user_id=? AND farm_id=?",(self.owner['actor_id'],clinical))
            con.execute("INSERT INTO role_profiles (tenant_id,farm_id,user_id,role) VALUES (?,?,?,?)",
                        (self.owner['tenant_id'],clinical,self.owner['actor_id'],'veterinarian'))
        async with self.page.expect_response("**/cost-summary"):
            await self.page.reload()
        await self.page.locator('#app-shell').wait_for(state='visible')
        await self.page.locator('#open-vault').click()
        await self.page.locator('#vault-action').select_option('unlock')
        await self.page.locator('#vault-passphrase').fill(phrase)
        await self.page.locator('#vault-form button[type=submit]').click()
        await self.page.locator('#vault-dialog').wait_for(state='hidden',timeout=8000)
        result=await self.page.evaluate("""async phrase=>{
            const {ReadVault}=await import('/static/read-vault.mjs');
            const vault=new ReadVault(),snap=await vault.unlock('browser-owner',phrase);
            vault.lock();
            return Object.fromEntries(Object.entries(snap.farmData).map(([farm,data])=>[farm,Object.keys(data.collections||{})]));
        }""",phrase)
        self.assertIn(farm,result)
        self.assertIn(retained,result)
        self.assertNotIn(removed,result)
        self.assertIn('/milk/observations',result[farm],"Opening the vault removed an earlier authorized collection")
        self.assertNotIn('/health/records',result[farm],"The viewer must lose previously readable clinical data")
        self.assertIn('/health/records',result[retained],"Role on a different farm does not change this farm's clinical authority")
        self.assertIn('/health/records',result[clinical])
        self.assertNotIn('/material-reconciliations',result[clinical],"Clinical authority alone must not retain private supply reconciliations")
        for keys in result.values():
            self.assertNotIn('/sharing/grants',keys,"Previously scoped grants must be read again")

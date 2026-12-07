"""Arabic UI journeys through Chromium, the BFF and the six native SQLite services."""
import json
import re
import sqlite3
import unittest
from contextlib import closing
from uuid import uuid4

from playwright.async_api import expect
from tests import test_browser_application_v6 as live


class BrowserCoreAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    stop_stack = classmethod(live.BrowserApplicationTests.stop_stack.__func__)
    login = live.BrowserApplicationTests.login
    records = live.BrowserApplicationTests.records
    add_animal = live.BrowserApplicationTests.add_animal
    async def domain(self,page,action,fields):
        await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
        await live.BrowserApplicationTests.domain(self,page,action,fields)
        await expect(self.page.locator('[data-refresh]').first).to_be_enabled()

    @classmethod
    def setUpClass(cls):
        live.BrowserApplicationTests.setUpClass.__func__(cls)
        # Add only the second farm and membership to the isolated fixture.
        # Login, scope verification and subsequent traffic use the real Access service.
        cls.second_farm = str(uuid4())
        with closing(sqlite3.connect(cls.state/'access.sqlite3')) as con,con:
            con.execute('PRAGMA foreign_keys=ON')
            con.execute('INSERT INTO farms VALUES (?,?,?)',
                        (cls.second_farm,cls.owner['tenant_id'],'يوم الحقل الثاني'))
            con.execute('INSERT INTO memberships(tenant_id,farm_id,user_id,role) VALUES (?,?,?,?)',
                        (cls.owner['tenant_id'],cls.second_farm,cls.owner['actor_id'],'owner'))

    async def asyncSetUp(self):
        await live.BrowserApplicationTests.asyncSetUp(self)
        await self.page.locator('#farm-select').select_option(self.owner['farm_id'])
        await expect(self.page.locator('#animal-count')).to_contain_text('حيوان')

    async def profile(self,tag):
        await self.page.locator('[data-page="herd"]').click()
        await self.page.get_by_role('button',name='عرض ملف الحيوان '+tag,exact=True).click()
        await expect(self.page.locator('#profile-title')).to_have_text(tag)

    async def weight(self,quantity,time,source):
        await self.page.locator('#open-weight').click()
        for selector,value in [('quantity',quantity),('observed',time),('method','scale-A'),('source',source)]:
            await self.page.locator('#weight-'+selector).fill(value)
        await self.page.locator('#weight-basis').select_option('measured')
        await self.page.locator('#weight-form button[type=submit]').click()
        await self.page.locator('#weight-dialog').wait_for(state='hidden')
        await expect(self.page.locator('#weight-list')).to_contain_text(source)

    async def query(self,page,collection,fields,route):
        await self.page.locator('[data-page="'+page+'"]').click()
        panel=self.page.locator('#page-'+page)
        await panel.locator('[data-collection-select]').select_option(collection)
        for name,value in fields.items():
            control=panel.locator('[name="'+name+'"]')
            if await control.evaluate('el=>el.tagName')=='SELECT':
                await control.select_option(value)
            else:
                await control.fill(value)
        async with self.page.expect_response(lambda r:route in r.url and r.request.method=='GET') as reply:
            await panel.locator('form button[type=submit]').click()
        response=await reply.value
        self.assertEqual(response.status,200,await response.text())
        return await response.json()

    async def test_species_identity_lifecycle_weight_birth_and_growth_roundtrip(self):
        for species in ('goat','sheep','cattle'):
            with self.subTest(species=species):
                await self.page.set_viewport_size({'width':390 if species=='sheep' else 1360,'height':844})
                tag='browser-profile-'+species
                if species=='sheep':
                    await self.page.locator('[data-page="herd"]').click()
                    await self.page.locator('#open-animal').click()
                    await self.page.locator('#animal-tag').fill(tag)
                    await self.page.locator('#animal-species').select_option(species)
                    await self.page.locator('#birth-mode').select_option('estimated')
                    for key,value in [('minimum','100'),('maximum','120'),('as-of','2026-11-30'),('source','مدونة تقدير العمر')]:
                        await self.page.locator('#birth-'+key).fill(value)
                    await self.page.locator('#animal-form button[type=submit]').click()
                    await self.page.locator('#animal-dialog').wait_for(state='hidden')
                    animal=next(a for a in (await self.records('/animals'))['items'] if a['tag']==tag)
                else:
                    animal=await self.add_animal(tag,species)
                await self.profile(tag)
                age=self.page.locator('#profile-facts')
                if species=='sheep':
                    for value in ('100','120','مدونة تقدير العمر'):
                        await expect(age).to_contain_text(value)
                else:
                    await expect(age).to_contain_text('العمر غير معروف')
                new_tag=tag+'-updated'
                await self.domain('records','core-tag',{'$animal_id':animal['id'],'tag':new_tag,
                                  'expected_version':'1','reason':'تأكيد ميداني'})
                await self.domain('records','core-lifecycle',{'$animal_id':animal['id'],'purpose':'fattening',
                                  'effective_at':'2026-12-01T10:01','expected_version':'2','reason':'تغيير النشاط'})
                await self.page.reload()
                await self.profile(new_tag)
                await expect(age).to_contain_text(animal['id'])
                await expect(age).to_contain_text(re.compile(r'fattening|تسمين'))
                self.assertEqual((await self.records('/animals/'+animal['id']))['purpose'],'fattening')
                await self.weight('20','2026-12-02T10:01',species+'-reading-one')
                if species=='goat':
                    await self.weight('22','2026-12-04T10:01',species+'-reading-two')
                    pair=sorted((await self.records('/animals/'+animal['id']+'/weights'))['items'],
                                key=lambda item:item['observed_at'])
                    for first,last,reason in [(pair[1],pair[0],'nonpositive_interval'),(pair[0],pair[1],None)]:
                        result=await self.query('records','core-growth',{'$animal_id':animal['id'],
                            'first_weight_id':first['id'],'last_weight_id':last['id']},'/growth?')
                        self.assertEqual((result['reason'],result['gain_kg']),(reason,None if reason else '2'))
                        if reason is None:self.assertEqual(result['kg_per_day'],{'numerator':'1','denominator':'1'})
                        await expect(self.page.locator('#page-records .domain-result')).to_contain_text(first['id'])
                        await expect(self.page.locator('#page-records .domain-result')).to_contain_text(last['id'])
        self.assertEqual(self.errors,[])

    async def test_group_transfer_preserves_farm_total_and_historical_membership(self):
        animal=await self.add_animal('browser-group-kid')
        groups=[]
        for name,count in [('فوج أ','2'),('فوج ب','3')]:
            await self.domain('groups','core-group',{'name':name,'species':'goat','effective_at':'2026-12-01T10:01',
                                                     'counted_headcount':count})
            groups.append(next(g for g in (await self.records('/groups'))['items'] if g['name']==name))
        a,b=(g['id'] for g in groups)
        before=await self.records('/headcount')
        await self.domain('groups','core-move',{'$group_id':a,'direction':'enter','animal_id':animal['id'],
                          'expected_version':'1','expected_animal_version':'1','effective_at':'2026-12-02T10:01'})
        await self.domain('groups','core-move',{'$group_id':b,'direction':'enter','animal_id':animal['id'],
                          'expected_version':'1','expected_animal_version':'2','from_group_id':a,'expected_source_version':'2',
                          'effective_at':'2026-12-04T10:01'})
        await self.page.reload()
        for group,when,identified,anonymous in [(a,'2026-12-03T10:01',1,2),(a,'2026-12-05T10:01',0,2),
                                                 (b,'2026-12-03T10:01',0,3),(b,'2026-12-05T10:01',1,3)]:
            row=await self.query('groups','core-snapshot',{'$group_id':group,'as_of':when},'/snapshot?')
            self.assertEqual((row['identified_headcount'],row['counted_headcount'],row['total_headcount']),
                             (identified,anonymous,identified+anonymous))
            self.assertEqual(row['animal_ids'],[animal['id']] if identified else [])
            await expect(self.page.locator('#page-groups .domain-result')).to_contain_text(group)
        after=await self.query('groups','core-count',{},'/headcount')
        panel=self.page.locator('#page-groups .domain-result')
        await expect(panel).to_contain_text('إجمالي الرؤوس')
        await expect(panel.get_by_text('إجمالي الرؤوس',exact=True).locator('xpath=following-sibling::dd[1]')).to_have_text(str(after['total_headcount']))
        for field in ('identified_headcount','counted_headcount','total_headcount'):
            self.assertEqual(before[field],after[field])
        self.assertEqual(self.errors,[])

    async def test_real_delayed_weight_response_cannot_replace_selected_profile_or_farm(self):
        first=await self.add_animal('browser-race-first')
        await self.weight('10','2026-12-01T10:01','old-farm-profile-evidence')
        second=await self.add_animal('browser-race-second')
        await self.weight('11','2026-12-01T10:01','current-profile-evidence')
        # Preserve the real HTTP result, simulating a completed transport which
        # can no longer be cancelled. No response bytes or domain data are invented.
        target_path='/api/farms/'+self.owner['farm_id']+'/animals/'+first['id']+'/weights'
        await self.page.add_init_script('''(path=>{
          const transport=window.fetch.bind(window);
          window.fetch=async (input,init={})=>{
            if(!window.holdWeight||new URL(input.url||input,location.href).pathname!==path)return transport(input,init);
            window.holdWeight=false;
            const response=await transport(input,{...init,signal:undefined});
            const data=await response.arrayBuffer();
            window.delayedStatus=response.status;
            window.actualDelayedBody=new TextDecoder().decode(data);
            await new Promise(resolve=>window.releaseWeight=resolve);
            return new Response(data,{status:response.status,headers:response.headers});
          };
        })('''+json.dumps(target_path)+')')
        await self.page.reload()
        for switch_farm,denied in ((False,False),(False,True),(True,False),(True,True)):
            farm_control=self.page.locator('#farm-select')
            if await farm_control.input_value()!=self.owner['farm_id']:
                await farm_control.select_option(self.owner['farm_id'])
            await self.page.get_by_role('button',name='عرض ملف الحيوان '+first['tag'],exact=True).wait_for()
            await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
            await self.page.evaluate('()=>{window.releaseWeight=null;window.holdWeight=true;}')
            # For the error case Access really revokes and restores the current
            # membership while the old request goes through the native stack.
            with closing(sqlite3.connect(self.state/'access.sqlite3')) as con:
                def membership(active):
                    with con:
                        con.execute('UPDATE memberships SET active=? WHERE farm_id=? AND user_id=?',
                                    (active,self.owner['farm_id'],self.owner['actor_id']))
                if denied:membership(0)
                try:
                    await self.profile(first['tag'])
                    await self.page.wait_for_function('()=>typeof window.releaseWeight==="function"')
                    self.assertEqual(await self.page.evaluate('window.delayedStatus'),403 if denied else 200)
                    if not denied:
                        self.assertIn('old-farm-profile-evidence',await self.page.evaluate('window.actualDelayedBody'))
                finally:
                    if denied:membership(1)
            if switch_farm:
                await self.page.locator('#farm-select').select_option(self.second_farm)
                await expect(self.page.locator('#animal-list')).to_contain_text('لا توجد حيوانات')
            else:
                await self.profile(second['tag'])
                await expect(self.page.locator('#weight-list')).to_contain_text('current-profile-evidence')
            await self.page.evaluate('async()=>{window.releaseWeight();await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));}')
            if switch_farm:
                await expect(self.page.locator('#animal-profile')).to_be_hidden()
                await expect(self.page.locator('#animal-list')).not_to_contain_text(first['tag'])
            else:
                await expect(self.page.locator('#profile-title')).to_have_text(second['tag'])
                await expect(self.page.locator('#weight-list')).to_contain_text('current-profile-evidence')
                await expect(self.page.locator('#weight-list')).not_to_contain_text('old-farm-profile-evidence')
        self.assertEqual(self.errors,[])

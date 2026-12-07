import test from 'node:test';
import assert from 'node:assert/strict';
import {scalarValue,bindPath} from '../../services/web/static/workbench.mjs';
import {animalPayload} from '../../services/web/static/serialization.mjs';
import {ApiClient,validReceipt,UncertainResultError} from '../../services/web/static/api.mjs';

test('structured quantities retain precise Arabic decimals and unknown differs from zero',()=>{
  assert.equal(scalarValue({kind:'decimal',name:'amount',label:'المبلغ'},'٩٢٢٣٣٧٢٠٣٦٨٥٤٧٧٥٨٫٠٧'),'92233720368547758.07');
  assert.equal(scalarValue({kind:'integer',name:'count',nullable:true},''),null);
  assert.equal(scalarValue({kind:'integer',name:'count',nullable:true},'٠'),0);
  assert.equal(scalarValue({kind:'decimal',name:'lon'},'-٠٤٤٫١'),'-44.1');
  assert.throws(()=>scalarValue({kind:'integer',name:'count'},'9007199254740993'));
});
test('missing tag stays absent without inventing an animal identifier',()=>{
  assert.equal(animalPayload({tag:'',species:'goat',sex:'unknown',birth_mode:'unknown'}).tag,null);
});
test('path values cannot introduce extra endpoints or change farm authority',()=>{
  assert.equal(bindPath('/groups/{$group_id}/moves',{$group_id:'abc-123'}),'/groups/abc-123/moves');
  for(const value of ['../other','a?farm_id=other','a/b','a%2fb'])assert.throws(()=>bindPath('/groups/{$group_id}',{$group_id:value}));
});
test('batch and delivery receipts require their own affirmative persistence evidence',()=>{
  assert.equal(validReceipt({items:[{id:'one'}]},'batch'),true);
  assert.equal(validReceipt({items:[]},'batch'),false);
  assert.equal(validReceipt({envelope:{event_id:'one'},receipt:'signed-ack',acknowledged_at:'time'},'delivery'),true);
  assert.equal(validReceipt({envelope:{event_id:'one'},receipt:null,acknowledged_at:null},'delivery'),false);
});
test('browser operations send captured actor and tenant guards while credentials stay in cookies',async()=>{
  let actual;
  const api=new ApiClient(async(_,args)=>{actual=args;return{status:201,ok:true,json:async()=>({items:[{id:'receipt'}]})};});
  await api.request('/api/farms/f/telemetry:batch',{method:'POST',body:'{}',csrf:'test',key:'test-operation',mutation:true,receiptKind:'batch',expectedActor:'a',expectedTenant:'t'});
  assert.equal(actual.headers['X-Operation-Actor'],'a');assert.equal(actual.headers['X-Operation-Tenant'],'t');assert.equal(actual.headers.Authorization,undefined);
});

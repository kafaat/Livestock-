import {test} from 'node:test';
import assert from 'node:assert/strict';
import {actions,buildSubmission,validateConditionalFields} from '../../services/web/static/workbench.mjs';

const refused=(id,body,field)=>assert.throws(()=>validateConditionalFields(id,body),
  error=>error.name==='InputError'&&error.field===field,`${id} should refuse on ${field}: ${JSON.stringify(body)}`);
const accepted=(id,body)=>assert.doesNotThrow(()=>validateConditionalFields(id,body));
const feeding={animal_id:'a',provided:'2'};
const interval={interval_start:'2026-01-01T00:00:00Z',interval_end:'2026-01-02T00:00:00Z'};

test('lifecycle accepts a purpose change alone',()=>{
  accepted('core-lifecycle',{purpose:'dairy'});
  refused('core-lifecycle',{purpose:'',status:null},'status');
});

test('transfer destination must differ from its origin',()=>{
  refused('material-movement',{kind:'transfer',from_location:'A',to_location:'A'},'to_location');
  accepted('material-movement',{kind:'waste',from_location:'A'});
});

test('feeding interval start and end come together',()=>{
  refused('supply-feeding',{...feeding,interval_start:interval.interval_start,source:'s'},'interval_end');
  refused('supply-feeding',{...feeding,interval_end:interval.interval_end},'interval_end');
});

test('a feeding interval needs its measurement source',()=>{
  refused('supply-feeding',{...feeding,...interval},'source');
  accepted('supply-feeding',{...feeding,...interval,source:'scale-log'});
});

test('known coverage needs an interval; unknown coverage does not',()=>{
  refused('supply-feeding',{...feeding,coverage:'partial'},'interval_start');
  accepted('supply-feeding',{...feeding,coverage:'unknown'});
  accepted('supply-feeding',{...feeding,...interval,source:'s',coverage:'complete_interval'});
});

test('measured mass balance needs provided, leftover, waste and source, zero included',()=>{
  const full={...feeding,leftover:'0',waste:'0',source:'s',measurement_basis:'measured_mass_balance'};
  accepted('supply-feeding',full);
  for(const key of ['provided','leftover','waste','source']){
    const {[key]:_,...missing}=full;
    refused('supply-feeding',missing,'provided');
  }
});

test('linking feed issues needs an animal, an interval and a provided amount',()=>{
  const linked={...feeding,...interval,source:'s',feed_issue_ids:['i1']};
  accepted('supply-feeding',linked);
  refused('supply-feeding',{...linked,animal_id:undefined,group_id:'g'},'animal_id');
  refused('supply-feeding',{...linked,interval_start:undefined,interval_end:undefined,source:undefined},'animal_id');
  refused('supply-feeding',{...linked,provided:undefined,planned:'2'},'animal_id');
});

test('the submitted body is checked after the action builder runs',()=>{
  const action=actions.find(a=>a.id==='supply-feeding');
  const raw={ration_id:'r',ration_version:1,group_id:'g',provided:'2',linked_issues:[{issue_id:'i1'}]};
  assert.throws(()=>buildSubmission(action,raw),error=>error.field==='animal_id');
  const body=buildSubmission(action,{...raw,group_id:undefined,animal_id:'a',...interval,source:'s'});
  assert.deepEqual(body.feed_issue_ids,['i1']);
  assert.equal('linked_issues' in body,false);
  const movement=actions.find(a=>a.id==='material-movement');
  assert.throws(()=>buildSubmission(movement,{$lot_id:'l',kind:'transfer',from_location:'A'}),error=>error.field==='to_location');
  assert.equal('$lot_id' in buildSubmission(movement,{$lot_id:'l',kind:'issue',from_location:'A'}),false);
});

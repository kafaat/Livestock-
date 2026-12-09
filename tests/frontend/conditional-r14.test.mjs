import {test} from 'node:test';
import assert from 'node:assert/strict';
import {validateConditionalFields} from '../../services/web/static/workbench.mjs';
test('material movement requires destination only for transfer',()=>{
  assert.throws(()=>validateConditionalFields('material-movement',{kind:'transfer',from_location:'A'}));
  assert.throws(()=>validateConditionalFields('material-movement',{kind:'issue',from_location:'A',to_location:'B'}));
  assert.doesNotThrow(()=>validateConditionalFields('material-movement',{kind:'transfer',from_location:'A',to_location:'B'}));
});
test('feeding requires one subject and explicit measurements including zero',()=>{
  assert.throws(()=>validateConditionalFields('supply-feeding',{animal_id:'a',group_id:'g',provided:'0'}));
  assert.throws(()=>validateConditionalFields('supply-feeding',{animal_id:'a'}));
  assert.doesNotThrow(()=>validateConditionalFields('supply-feeding',{animal_id:'a',provided:'0'}));
});
test('lifecycle requires a change',()=>{
  assert.throws(()=>validateConditionalFields('core-lifecycle',{}));
  assert.doesNotThrow(()=>validateConditionalFields('core-lifecycle',{status:'sold'}));
});

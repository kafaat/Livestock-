/** Independent v8 permission review: real policy behavior, not source-text checks. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {readAllowed,admittedReadCollection} from '../../services/web/static/read-policy.mjs';

const reader=permission=>permission==='herd.read';
const clinician=permission=>['herd.read','health.read'].includes(permission);
const clinicalTask={id:'task-source',visibility:'clinical',follow_up_case_id:'case-source',title:'Private task'};

test('clinical task visibility controls cached reads independently of category and query spelling',()=>{
  for(const suffix of ['/tasks','/tasks?include_clinical=false','/tasks?include_clinical=t','/tasks?include_clinical=y']){
    assert.equal(admittedReadCollection(suffix),true,suffix);
    assert.equal(readAllowed(suffix,{items:[clinicalTask]},reader),false,suffix);
    assert.equal(readAllowed(suffix,{items:[clinicalTask]},clinician),true,suffix);
  }
});

test('every positive bool alias and unclassified include value requires current health authority',()=>{
  for(const value of ['true','True','1','on','yes','t','T','y','Y','unclassified']){
    assert.equal(readAllowed('/tasks?include_clinical='+value,{items:[]},reader),false,value);
    assert.equal(readAllowed('/attachments?include_clinical='+value,{items:[]},reader),false,value);
  }
  for(const value of ['false','False','0','off','no','f','F','n','N']){
    assert.equal(readAllowed('/tasks?include_clinical='+value,{items:[]},reader),true,value);
  }
});

test('linked task and nested clinical task metadata cannot be downgraded by an absent category',()=>{
  assert.equal(readAllowed('/tasks',{items:[{id:'linked',follow_up_case_id:'private-case'}]},reader),false);
  assert.equal(readAllowed('/follow-up/cases/case-source',{
    id:'case-source',category:'general',task:clinicalTask},reader),false);
  assert.equal(readAllowed('/follow-up/cases/case-source',{id:'case-source'},reader),false);
  assert.equal(readAllowed('/follow-up/cases/case-source/outcomes',{items:[{id:'result',category:'clinical'}]},reader),false);
});

test('general records and historical tasks stay usable with herd read permission',()=>{
  for(const [suffix,value] of [
    ['/tasks',{items:[{id:'historical',title:'General task'}]}],
    ['/tasks',{items:[{id:'new-general',visibility:'general',follow_up_case_id:'general-case'}]}],
    ['/tasks/task-source/executions',{items:[{category:'general',outcome:'completed'}]}],
    ['/attachments',{items:[{category:'general',resource_type:'animal',resource_id:'animal-1'}]}],
    ['/follow-up/cases?category=general',{items:[{category:'general'}]}],
  ])assert.equal(readAllowed(suffix,value,reader),true,suffix);
});

test('sensitive category records and explicit category queries require health permission even when empty',()=>{
  for(const [suffix,value] of [
    ['/follow-up/cases?category=clinical',{items:[]}],
    ['/follow-up/cases/private-case/outcomes',{items:[]}],
    ['/tasks/private-task/executions',{items:[]}],
    ['/attachments',{items:[{category:'clinical'}]}],
    ['/tasks/task-source/executions',{items:[{category:'clinical'}]}],
  ]){
    assert.equal(readAllowed(suffix,value,reader),false,suffix);
    assert.equal(readAllowed(suffix,value,clinician),true,suffix);
  }
});

test('path admission and all declared permissions remain necessary for any cached value',()=>{
  for(const path of ['/tasks?include_clinical=true&include_clinical=false','/tasks?token=hidden',
    '/tasks/../health/records','//tasks','/tasks#secret','/not-a-route']){
    assert.equal(admittedReadCollection(path),false,path);
    assert.equal(readAllowed(path,{items:[]},()=>true),false,path);
  }
  for(const path of ['/shared/tasks','/sharing/grants','/assistant/explain']){
    assert.equal(readAllowed(path,{items:[]},()=>true),false,path);
  }
  assert.equal(readAllowed('/reports/farm-cycle?from_at=one&until_at=two&revenue_basis=sale',{},
    permission=>permission==='economics.read'),false);
  assert.equal(readAllowed('/reports/farm-cycle?from_at=one&until_at=two&revenue_basis=sale',{},
    permission=>['economics.read','operations.read','herd.read'].includes(permission)),true);
});

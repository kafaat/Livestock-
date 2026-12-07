/** Admission and current-permission checks for the encrypted read replica. */
import {coreCollections} from './core-catalog.mjs';
import {operationCollections} from './operations-catalog.mjs';
import {completionCollections} from './completion-catalog.mjs';
import {continuationCollections} from './continuation-catalog.mjs';

const routes=[...coreCollections,...operationCollections,...completionCollections,...continuationCollections,
  ...Object.entries({'/animals':'herd.read','/feed-lots':'operations.read','/feed-issues':'operations.read','/cost-summary':'operations.read'})
    .map(([path,permission])=>({path,permission}))];
export const liveAuthorityRead=suffix=>/^\/(?:shared\/|sharing\/|sahool\/|assistant\/)/.test(suffix);

function admittedRoute(suffix){
  if(typeof suffix!=='string'||suffix.length>4096||!suffix.startsWith('/')||/[#\\]/.test(suffix)||suffix.includes('//'))return null;
  const [path,query]=suffix.split(/\?(.*)/s),parts=path.split('/'),params=new URLSearchParams(query);
  if([...params.keys()].length!==new Set(params.keys()).size)return null;
  return routes.find(route=>{
    if(route.liveAuthority)return false;
    const expected=route.path.split('/');
    if(expected.length!==parts.length||!expected.every((part,index)=>part.startsWith('{$')?
      /^[a-zA-Z0-9_-]{1,128}$/.test(parts[index]):part===parts[index]))return false;
    const filters=new Set((route.queryfields||route.fields||[]).map(field=>field.name));
    return [...params.keys()].every(key=>!key.startsWith('$')&&filters.has(key));
  })||null;
}

export const admittedReadCollection=suffix=>Boolean(admittedRoute(suffix));

export function readAllowed(suffix,value,permits){
  const route=admittedRoute(suffix);
  if(!route||liveAuthorityRead(suffix)||!permits(route.permission)||!(route.permissions||[]).every(permits))return false;
  const [path,query]=suffix.split(/\?(.*)/s),params=new URLSearchParams(query);
  // These owner routes deliberately share general and clinical resources. Their
  // URL pattern alone cannot establish the permission needed for a saved value.
  if(/^\/(?:follow-up\/cases(?:\/[^/]+(?:\/outcomes)?)?|tasks(?:\/[^/]+\/executions)?|attachments)$/.test(path)){
    const rows=Array.isArray(value?.items)?value.items:[value];
    const inclusion=params.get('include_clinical');
    const clinicalQuery=params.get('category')==='clinical'||(inclusion!==null&&!/^(?:false|0|off|no|f|n)$/i.test(inclusion));
    const clinicalRecord=rows.some(row=>row?.category==='clinical'||row?.visibility==='clinical'||row?.task?.visibility==='clinical');
    // A follow-up receipt without its owner-issued category cannot be treated
    // as public/general. Historical generic tasks predate clinical follow-up.
    const unknownCase=path.startsWith('/follow-up/cases')&&rows.some(row=>!['general','clinical'].includes(row?.category));
    const unknownLinkedTask=rows.some(row=>row?.follow_up_case_id&&!['general','clinical'].includes(row?.visibility));
    const mixedChild=/^\/(?:follow-up\/cases\/[^/]+\/outcomes|tasks\/[^/]+\/executions)$/.test(path);
    const unknownParent=mixedChild&&(!rows.length||rows.some(row=>!['general','clinical'].includes(row?.category)));
    if((clinicalQuery||clinicalRecord||unknownCase||unknownLinkedTask||unknownParent)&&!permits('health.read'))return false;
  }
  return true;
}

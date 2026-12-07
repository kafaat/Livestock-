/** One read-query contract governs UI filters, paging and encrypted read caching. */
import {readQueries} from './read-queries.mjs';
const labels={limit:'عدد السجلات في الصفحة',offset:'تجاوز عدد سجلات',after:'بعد تسلسل الحدث',device_id:'معرّف الجهاز',animal_id:'الحيوان',stale_after:'حد تقادم الموقع بالثواني',include_clinical:'تضمين السجلات السريرية؛ يتطلب صلاحية صحية'};
export function withReadOptions(collection){
  const actual=collection.path.split('/');
  const contract=readQueries.find(route=>{
    const pattern=route.path.split('/');
    return pattern.length===actual.length&&pattern.every((part,index)=>part.startsWith('{')?actual[index].startsWith('{$'):part===actual[index]);
  });
  const fields=[...(collection.queryfields||collection.fields||[])];
  for(const name of contract?.query||[]){
    if(!fields.some(field=>field.name===name))fields.push({name,label:labels[name]||name,
      kind:['limit','offset','after','stale_after'].includes(name)?'integer':name==='animal_id'?'animal':name==='include_clinical'?'select':'text',required:false,
      ...(name==='include_clinical'?{options:[['false','السجلات العامة فقط'],['true','العامة والسريرية المأذونة']]}:{})});
  }
  return {...collection,queryfields:fields,paging:contract?.query.includes('offset')?'offset':contract?.query.includes('after')?'after':null};
}

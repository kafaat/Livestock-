/** v7 forms and owner-backed evidence views, including the bounded Arabic explainer. */
import {withReadOptions} from './read-options.mjs';
const field=(name,label,kind='text',required=true,extra={})=>({name,label,kind,required,...extra});
const optional=(name,label,kind='text',extra={})=>field(name,label,kind,false,extra);
const choice=(name,label,options,required=true)=>field(name,label,'select',required,{options});
const units=[['L','لتر'],['kg','كيلوغرام']];
const species=[['goat','ماعز'],['sheep','أغنام'],['cattle','أبقار']];
const activities=[['dairy','إنتاج الحليب'],['meat','اللحم'],['breeding','التكاثر'],['calf_rearing','تربية العجول'],['fattening','التسمين'],['maintenance','المحافظة'],['mixed','مختلط']];
const version=field('expected_version','الإصدار الحالي للجلسة','integer');
const session=field('$session_id','معرّف جلسة الحليب');
const source=field('source','مصدر السجل');
const reference=field('reference','مرجع المستند');
const reason=field('reason','سبب التصرف أو التصحيح');
const unit=choice('unit','وحدة الجلسة نفسها',units);
const quantity=field('quantity','الكمية','decimal');
export const completionActions=[
  {id:'milk-session',title:'تسجيل إنتاج جلسة حليب للمصالحة',page:'milk',path:'/milk/sessions',permission:'herd.write',fields:[
    field('session_ref','معرّف الجلسة في سجل المصدر'),choice('level','مستوى القياس',[['individual','حيوان واحد'],['group','مجموعة'],['tank','خزان']]),
    field('subject_id','معرّف الحيوان أو المجموعة أو الخزان'),choice('species','النوع',species),choice('activity','النشاط',activities),quantity,unit,
    field('interval_start','بداية الجلسة','datetime'),field('interval_end','نهاية الجلسة','datetime'),source,
    optional('lactation_id','معرّف دورة الإدرار للقياس الفردي'),optional('calibration_ref','مرجع المعايرة')]},
  {id:'milk-disposition',title:'تسجيل تصرف بكمية من جلسة الحليب',page:'milk',path:'/milk/sessions/{$session_id}/dispositions',permission:'herd.write',fields:[
    session,version,choice('disposition','التصرف النهائي للكمية',[['excluded','مستبعد'],['calf_internal','للعجول أو الاستخدام الداخلي'],['delivered','مسلّم'],['sold','مباع']]),
    quantity,unit,field('occurred_at','وقت التصرف','datetime'),source,reference,reason,
    optional('health_decision_id','مرجع قرار سحب أو إفراج بشري')]},
  {id:'milk-correction',title:'تصحيح كمية مع حفظ السجل السابق',page:'milk',path:'/milk/sessions/{$session_id}/corrections',permission:'herd.write',fields:[
    session,version,choice('target_type','الواقعة المصححة',[['production','إنتاج الجلسة'],['disposition','تصرف سابق']]),field('target_id','معرّف الواقعة الأصلية'),
    {...quantity,label:'الكمية الصحيحة الجديدة؛ صفر لإلغاء الكمية'},unit,field('corrected_at','وقت التصحيح','datetime'),source,reference,reason]},
];
const period=[field('from_at','بداية الفترة','datetime'),field('until_at','نهاية الفترة','datetime')];
export const completionCollections=[
  {id:'milk-sessions',title:'جلسات الإنتاج القابلة للمصالحة',page:'milk',path:'/milk/sessions',permission:'herd.read'},
  {id:'milk-reconciliation',title:'مصالحة الإنتاج والتصرفات والتصحيحات',page:'milk',path:'/milk/sessions/{$session_id}/reconciliation',permission:'herd.read',fields:[session]},
  {id:'reproduction-summary',title:'فحوص الحمل والمواعيد والولادات كل على حدة',page:'records',path:'/animals/{$animal_id}/reproduction-summary',permission:'herd.read',fields:[field('$animal_id','الحيوان','animal')]},
  {id:'growth-cost',title:'تكلفة النمو وتوافق أدلة الوزن والعلف',page:'finance',path:'/reports/growth-cost',permission:'economics.read',permissions:['herd.read','operations.read'],fields:[
    field('animal_id','الحيوان','animal'),field('first_weight_id','معرّف الوزن الأول'),field('last_weight_id','معرّف الوزن الأخير'),choice('activity','النشاط',activities)]},
  {id:'milk-cost',title:'تكلفة الحليب المستبعد من تخصيص الجلسة',page:'finance',path:'/reports/milk-cost',permission:'economics.read',permissions:['herd.read','operations.read'],fields:[field('session_id','معرّف جلسة الحليب')]},
  {id:'operations-report',title:'تقرير الرعي والتغذية والتكلفة لفترة',page:'grazing',path:'/reports/operations',permission:'economics.read',permissions:['herd.read','operations.read'],fields:[
    ...period,optional('plan_id','خطة رعي محددة'),choice('species','النوع',species,false),choice('activity','النشاط',activities,false)]},
  {id:'assistant-animal',title:'تفسير هوية الحيوان وآخر وزن متاح',page:'assistant',path:'/assistant/animal',permission:'herd.read',liveAuthority:true,fields:[field('animal_id','الحيوان','animal')]},
  {id:'assistant-alert',title:'تفسير الملاحظة وآخر مراجعة لها',page:'assistant',path:'/assistant/alert',permission:'tracking.read',liveAuthority:true,fields:[field('alert_id','معرّف الملاحظة')]},
  {id:'assistant-health',title:'تفسير سجل صحي مأذون',page:'assistant',path:'/assistant/health',permission:'health.read',liveAuthority:true,fields:[field('record_id','معرّف السجل الصحي')]},
  {id:'assistant-period',title:'تفسير التقرير المالي وحدود اكتماله',page:'assistant',path:'/assistant/period',permission:'economics.read',liveAuthority:true,fields:[
    ...period,choice('revenue_basis','الأساس المالي',[['sale','وقائع البيع'],['invoice','الفواتير']])]},
].map(withReadOptions);

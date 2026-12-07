/** Explicit human follow-up and a source-qualified mixed-farm period view. */
import {withReadOptions} from './read-options.mjs';
const field=(name,label,kind='text',required=true,extra={})=>({name,label,kind,required,...extra});
const choice=(name,label,options,required=true)=>field(name,label,'select',required,{options});
const category=choice('category','نوع المتابعة',[['general','متابعة عامة'],['clinical','متابعة سريرية بصلاحية صحية']]);
const casePath=field('$resource_id','معرّف حالة المتابعة');
const source=field('source','مرجع القرار البشري');
const species=[['goat','ماعز'],['sheep','أغنام'],['cattle','أبقار']];
const activities=[['dairy','إنتاج الحليب'],['meat','اللحم'],['breeding','التكاثر'],['calf_rearing','تربية العجول'],['fattening','التسمين'],['maintenance','المحافظة'],['mixed','مختلط']];
export const continuationActions=[
  {id:'followup-open',title:'فتح متابعة ومهمة من ملاحظة مسجلة',page:'records',path:'/follow-up/cases',permission:'herd.write',fields:[
    field('animal_id','الحيوان','animal'),category,
    choice('source_kind','نوع سجل المصدر',[['tracking_alert','تنبيه رصد'],['health_observation','ملاحظة صحية؛ تتطلب متابعة سريرية']]),
    field('source_id','معرّف التنبيه أو الملاحظة'),field('expected_source_version','إصدار المصدر الذي تمت مراجعته','integer'),
    field('opened_at','وقت قرار المتابعة','datetime'),source,
    field('note','ملاحظة المسؤول؛ لا تنشئ تشخيصًا تلقائيًا'),field('task_title','المهمة البشرية المطلوبة'),field('due_at','موعد المهمة','datetime')]},
  {id:'followup-outcome',title:'تسجيل نتيجة بشرية للمتابعة والمهمة',page:'records',path:'/follow-up/cases/{$resource_id}/outcomes',permission:'herd.write',fields:[
    casePath,field('expected_version','الإصدار الحالي للمتابعة','integer'),field('occurred_at','وقت النتيجة','datetime'),source,
    choice('outcome','نتيجة المتابعة',[['resolved','محسومة بقرار بشري؛ إغلاق'],['needs_follow_up','تحتاج متابعة إضافية'],['referred','إحالة إلى مختص'],['dismissed','استبعاد موثق؛ إغلاق'],['uncertain','غير محسومة']]),
    choice('task_outcome','نتيجة تنفيذ المهمة',[['completed','تنفيذ مسجل كمكتمل'],['partial','تنفيذ جزئي'],['failed','لم تنجح المهمة']]),
    field('note','النتيجة وأساسها المسجل؛ ليست توصية علاجية')]},
];
export const continuationCollections=[
  {id:'followup-cases',title:'حالات المتابعة ومهامها',page:'records',path:'/follow-up/cases',permission:'herd.read',fields:[{...category,required:false}]},
  {id:'followup-case',title:'مصدر المتابعة وحالتها الحالية',page:'records',path:'/follow-up/cases/{$resource_id}',permission:'herd.read',fields:[casePath]},
  {id:'followup-outcomes',title:'النتائج البشرية المسجلة للمتابعة',page:'records',path:'/follow-up/cases/{$resource_id}/outcomes',permission:'herd.read',fields:[casePath]},
  {id:'farm-cycle',title:'دورة المزرعة حسب النوع والنشاط ومصادر المال',page:'finance',path:'/reports/farm-cycle',permission:'economics.read',permissions:['herd.read','operations.read'],fields:[
    field('from_at','بداية الفترة','datetime'),field('until_at','نهاية الفترة','datetime'),
    choice('revenue_basis','أساس الإيراد الموثق',[['sale','وقائع البيع'],['invoice','الفواتير']]),
    choice('species','نوع محدد؛ اتركه فارغًا للمزرعة',species,false),choice('activity','نشاط محدد؛ اتركه فارغًا للجميع',activities,false)]},
].map(withReadOptions);

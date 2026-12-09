import {withReadOptions} from './read-options.mjs';
const f=(name,label,kind='text',required=true,extra={})=>({name,label,kind,required,...extra});
const opt=(name,label,kind='text',extra={})=>f(name,label,kind,false,extra);
const select=(name,label,options,required=true)=>f(name,label,'select',required,{options});
const units=[['kg','كيلوغرام'],['g','غرام']];
const species=[['goat','ماعز'],['sheep','أغنام'],['cattle','أبقار']];
const currencies=['SAR','YER','USD','EUR','AED','QAR'].map(x=>[x,x]);
const activities=[['dairy','إنتاج الحليب'],['meat','اللحم'],['breeding','التكاثر'],['calf_rearing','تربية العجول'],['fattening','التسمين'],['maintenance','المحافظة'],['mixed','مختلط']];
const at=f('occurred_at','وقت الواقعة','datetime');
const version=f('expected_version','الإصدار الحالي','integer');
const rationFields=[f('name','اسم العليقة'),select('species','النوع',species),select('activity','النشاط',activities),
  select('state','حالة الوصفة',[['draft','مسودة'],['approved','وصفة معتمدة في المزرعة']]),f('source','مصدر الوصفة'),
  f('components','مكونات الوصفة','array',true,{fields:[f('name','المكوّن'),f('quantity','الكمية','decimal'),select('unit','الوحدة',units)]}),
  opt('analysis','تحليل المادة الجافة','object',{fields:[f('source','مصدر التحليل'),f('dry_matter_percent','نسبة المادة الجافة','decimal')]}),
  opt('price','سعر مرجعي','object',{fields:[f('amount','المبلغ','decimal'),select('currency','العملة',currencies),f('per_quantity','لكمية','decimal'),select('unit','الوحدة',units),f('source','المصدر')]}),
  opt('target','الهدف المسجّل'),opt('assigned_group_id','المجموعة المحددة','group'),opt('valid_from','بداية الصلاحية','datetime'),opt('valid_until','نهاية الصلاحية','datetime')];
const action=(id,title,page,path,fields,permission,extra={})=>({id,title,page,path,fields,permission,
  ...(path.startsWith('/material-reconciliations')?{permissions:['health.read']}:{}),...extra});

const materialUnits=[...units,['mg','مليغرام'],['mL','مليلتر'],['L','لتر'],['tablet','قرص'],['unit','وحدة']];
const allocationFields=[f('name','اسم السياسة'),f('period_start','بداية الفترة','datetime'),f('period_end','نهاية الفترة','datetime'),
  select('basis','أساس التوزيع',[['head_days','أيام رؤوس موثقة'],['labor_hours','ساعات عمل موثقة'],['actual_issue','صرف فعلي موثق']]),
  f('source','مرجع السياسة'),f('centers','مراكز التكلفة','array',true,{fields:[f('center_id','معرف المركز'),f('source','مصدر الوزن'),
    opt('weight','وزن المركز المرصود','decimal',{nullable:true}),select('species','النوع',species,false),opt('activity','النشاط')]})];
export const operationActions=[
  action('material-lot','استلام دفعة مواد أو أدوية','nutrition','/material-lots',[
    select('kind','نوع الدفعة',[['material','مواد'],['medication','دواء']]),f('product','اسم المنتج'),f('batch_ref','مرجع التشغيلة'),f('supplier_ref','مرجع المورد'),
    f('source','مصدر الاستلام'),f('location','المخزن أو الموقع'),f('received_at','وقت الاستلام','datetime'),f('quantity','الكمية','decimal'),
    select('unit','الوحدة',materialUnits),f('total_cost','التكلفة الإجمالية','decimal'),select('currency','العملة',currencies),opt('reorder_at','حد إعادة الطلب','decimal')],'operations.write'),
  action('material-movement','نقل مادة أو تسجيل صرف أو فاقد','nutrition','/material-lots/{$lot_id}/movements',[
    f('$lot_id','معرف الدفعة'),select('kind','الحركة',[['transfer','نقل'],['issue','صرف مادة'],['waste','فاقد']]),f('from_location','موقع المصدر'),
    opt('to_location','الموقع المستقبل للنقل'),f('quantity','الكمية','decimal'),select('unit','الوحدة المسجلة',materialUnits),version,at,f('reason','سبب الحركة')],'operations.write'),
  action('material-link','فتح مطابقة دواء مع إعطاء مسجل','records','/material-reconciliations',[f('lot_id','معرف دفعة الدواء'),
    f('administration_id','معرف واقعة الإعطاء'),f('from_location','موقع الصرف'),f('reason','سبب المطابقة')],'operations.write'),
  action('material-link-correction','تصحيح بيانات مطابقة معلّقة','records','/material-reconciliations/{$link_id}/corrections',[
    f('$link_id','معرف طلب المطابقة'),version,f('lot_id','معرف الدفعة الصحيح'),f('administration_id','معرف واقعة الإعطاء'),
    f('from_location','موقع الصرف الصحيح'),f('reason','سبب التصحيح')],'operations.write'),
  action('material-resolve','مطابقة الإعطاء وصرف الكمية الموثقة','records','/material-reconciliations/{$link_id}/resolve',[
    f('$link_id','معرف طلب المطابقة'),version],'operations.write'),
  action('allocation-policy','توثيق سياسة توزيع تكلفة','finance','/allocation-policies',allocationFields,'economics.write'),
  action('allocation-version','إصدار سياسة توزيع جديد','finance','/allocation-policies/{$policy_id}/versions',[
    f('$policy_id','معرف السياسة'),version,...allocationFields],'economics.write'),
  action('cost-allocation','توزيع مصروفات مؤكدة على المراكز','finance','/cost-allocations',[
    f('policy_id','معرف سياسة التوزيع'),f('policy_version','إصدار السياسة','integer'),
    f('sources','وقائع المصروفات','array',true,{fields:[f('event_id','معرف الحدث المؤكد')]})],'economics.write',
    {build:({sources,...body})=>({...body,source_event_ids:sources.map(row=>row.event_id)})}),
  action('supply-ration','تسجيل وصفة عليقة','nutrition','/rations',rationFields,'operations.write'),
  action('supply-ration-version','إصدار جديد للوصفة','nutrition','/rations/{$ration_id}/versions',[f('$ration_id','معرّف العليقة'),version,...rationFields],'operations.write'),
  action('supply-feeding','تسجيل تقديم العلف وبقاياه','nutrition','/feedings',[
    f('ration_id','معرّف العليقة'),f('ration_version','إصدار الوصفة','integer'),opt('animal_id','حيوان واحد','animal'),opt('group_id','أو مجموعة','group'),at,
    select('activity','النشاط',activities),select('unit','الوحدة',units),
    ...[['planned','الكمية المخططة'],['provided','الكمية المقدّمة'],['leftover','الباقي المقاس'],['waste','الفاقد المقاس']].map(([n,l])=>opt(n,l,'decimal',{help:'الفراغ يعني غير معلوم. اكتب صفرًا فقط إذا جرى القياس وكانت النتيجة صفرًا.'})),
    opt('interval_start','بداية فترة القياس عند توثيق تكلفة النمو','datetime'),opt('interval_end','نهاية فترة القياس','datetime'),
    opt('source','مرجع دليل القياس للفترة'),select('measurement_basis','أساس قياس التغذية',[['measured_mass_balance','قياسات المقدّم والباقي والفاقد'],['estimated','تقديري'],['unknown','غير معلوم']],false),
    select('coverage','تغطية الفترة',[['complete_interval','توثيق الفترة كاملة'],['partial','جزئية'],['unknown','غير معلومة']],false),
    opt('linked_issues','وقائع الصرف الموثقة لهذه التغذية','array',{fields:[f('issue_id','معرّف واقعة الصرف')]})
  ],'operations.write',{build:({linked_issues,...body})=>({...body,...(linked_issues?.length?{feed_issue_ids:linked_issues.map(row=>row.issue_id)}:{})})}),
  action('supply-movement','تسجيل مرتجع أو فاقد أو تسوية','nutrition','/feed-lots/{$lot_id}/movements',[
    f('$lot_id','معرّف دفعة العلف'),select('kind','نوع الحركة',[['return','مرتجع من صرف سابق'],['waste','فاقد من المخزون'],['adjustment','تسوية موثّقة']]),
    select('direction','اتجاه التسوية فقط',[['increase','زيادة'],['decrease','نقص']],false),f('quantity','الكمية','decimal'),select('unit','الوحدة',units),
    f('reason','سبب الحركة'),version,at,opt('issue_id','معرّف الصرف عند المرتجع'),opt('movement_id','مرجع حركة مرتبطة')
  ],'operations.write'),
  action('finance-record','تسجيل بيع أو فاتورة أو تحصيل','finance','/financial-records',[
    select('kind','نوع السجل',[['invoice','فاتورة'],['collection','تحصيل نقدي لفاتورة'],['sale','واقعة بيع']]),
    f('reference','مرجع المستند'),select('currency','العملة',currencies),f('amount','المبلغ','decimal'),at,
    opt('invoice_id','معرّف الفاتورة عند التحصيل'),select('species','النوع',species,false),select('activity','النشاط',activities,false)
  ],'economics.write',{build:v=>({...v,ledger_owner:'local_operational'})}),
  action('finance-erp','توثيق مرجع دفاتر خارجية','finance','/financial-records',[f('reference','مرجع المستند في النظام المالي'),at,select('species','النوع',species,false),select('activity','النشاط',activities,false)],
    'economics.write',{build:v=>({...v,kind:'reference',ledger_owner:'external_erp'})}),
  action('finance-reverse','عكس سجل مالي مع حفظ تاريخه','finance','/financial-records/{$record_id}/reverse',[f('$record_id','معرّف السجل'),version,f('reason','سبب العكس')],'economics.write'),
  action('tracking-device','تسجيل جهاز للرصد','tracking','/devices',[
    f('name','اسم الجهاز'),f('external_id','معرّف الجهاز لدى المزوّد'),f('provider','اسم المزوّد'),
    f('qualified_species','الأنواع المصرّح برصدها','multiselect',true,{options:species,help:'هذا تعريف لنطاق الرصد المسجّل، ولا يثبت تأهيل الجهاز للتحكم الفعلي.'}),f('source_reference','مرجع توثيق الجهاز')
  ],'tracking.write'),
  action('tracking-assignment','تخصيص جهاز لحيوان','tracking','/device-assignments',[f('device_id','معرّف الجهاز'),f('animal_id','الحيوان','animal'),f('effective_from','بداية التخصيص','datetime'),version,f('reason','سبب التخصيص أو النقل'),opt('boundary_id','معرّف حدود المرعى المرجعية','text',{help:'مرجع إداري اختياري. تُحفظ الحدود السارية وقت كل قياس؛ لا يثبت هذا وجود الحيوان داخلها أو تطبيق الجهاز لها.'})],'tracking.write'),
  action('tracking-import','إدخال قياسات مرصودة','tracking','/telemetry:batch',[
    f('events','القياسات من مصدرها','array',true,{fields:[f('provider_event_id','معرّف القياس الأصلي'),f('device_id','معرّف الجهاز'),f('observed_at','وقت الرصد الأصلي','datetime'),
      select('kind','نوع القياس',[['position','موقع'],['heartbeat','إشارة اتصال'],['activity','ملاحظة نشاط']]),
      opt('latitude','خط العرض','decimal'),opt('longitude','خط الطول','decimal'),opt('accuracy_m','دقة الموقع بالأمتار','decimal'),opt('activity','ملاحظة النشاط')],help:'إدخال يدوي موثّق. لا يعني وجود اتصال مباشر بجهاز فعلي.'})
  ],'tracking.write',{receiptKind:'batch'}),
  action('tracking-alert','تسجيل ملاحظة تحتاج مراجعة','tracking','/alerts',[f('animal_id','الحيوان','animal'),f('observation','الملاحظة'),f('observed_at','وقت الرصد','datetime'),f('source_reference','مصدر الملاحظة')],'tracking.write'),
  action('tracking-review','مراجعة ملاحظة','tracking','/alerts/{$alert_id}/reviews',[f('$alert_id','معرّف الملاحظة'),version,
    select('outcome','نتيجة المراجعة',[['confirmed_observation','تأكيد الملاحظة'],['false_positive','إنذار غير صحيح'],['uncertain','لم يُحسم']]),f('note','ملاحظات المراجع'),opt('follow_up','المتابعة المقترحة')],'tracking.write'),
  ...[['core','القطيع','herd.write'],['supply','الأعلاف','operations.write'],['tracking','التتبّع','tracking.write']].map(([owner,label,permission])=>
    action(`${owner}-dispatch`,`إعادة تسليم حدث ${label}`,'sync',`/${owner}/outbox/dispatch`,[f('event_id','معرّف الحدث المحفوظ')],permission,{receiptKind:'delivery'})),
];
export const operationCollections=[
  {id:'material-stock',title:'أرصدة دفعات المواد ومواقعها وحدود الطلب',page:'nutrition',path:'/material-lots',permission:'operations.read'},
  {id:'material-reconciliations',title:'حالة مطابقة الأدوية مع الوقائع السريرية',page:'records',path:'/material-reconciliations',permission:'health.read',permissions:['operations.read']},
  {id:'period-contribution',title:'مساهمة المبيعات أو الفواتير في فترة محددة',page:'finance',path:'/reports/period',permission:'economics.read',
    fields:[f('from_at','بداية الفترة','datetime'),f('until_at','نهاية الفترة','datetime'),select('revenue_basis','الأساس المالي',[['sale','وقائع البيع'],['invoice','الفواتير']])]},
  {id:'material-movements',title:'حركات دفعة مادة بحسب الموقع',page:'nutrition',path:'/material-lots/{$lot_id}/movements',
    fields:[f('$lot_id','معرف الدفعة')],permission:'operations.read'},
  {id:'allocation-policies',title:'سياسات التوزيع وإصداراتها',page:'finance',path:'/allocation-policies',permission:'economics.read'},
  {id:'cost-allocations',title:'التوزيعات ومصادرها وتصحيحاتها',page:'finance',path:'/cost-allocations',permission:'economics.read'},
  {id:'rations-list',title:'الوصفات وإصداراتها',page:'nutrition',path:'/rations',permission:'operations.read'},
  {id:'feeding-list',title:'سجل التقديم والبقايا',page:'nutrition',path:'/feedings',permission:'operations.read'},
  {id:'finance-summary',title:'التقرير المالي وتغطية المصادر',page:'finance',path:'/reports/summary',permission:'economics.read'},
  {id:'finance-records',title:'المستندات والتحصيل والعكس',page:'finance',path:'/financial-records',permission:'economics.read'},
  {id:'tracking-map',title:'المواقع وعمر آخر رصد',page:'tracking',path:'/map',permission:'tracking.read'},
  {id:'tracking-devices',title:'الأجهزة المسجّلة',page:'tracking',path:'/devices',permission:'tracking.read'},
  {id:'tracking-assignments',title:'تاريخ تخصيص الأجهزة',page:'tracking',path:'/device-assignments',permission:'tracking.read'},
  {id:'tracking-measures',title:'القياسات المستلمة',page:'tracking',path:'/telemetry',permission:'tracking.read'},
  {id:'tracking-alerts',title:'الملاحظات ومراجعاتها',page:'tracking',path:'/alerts',permission:'tracking.read'},
  {id:'tracking-alert-detail',title:'تفاصيل الملاحظة',page:'tracking',path:'/alerts/{$alert_id}',queryfields:[f('$alert_id','معرّف الملاحظة')],permission:'tracking.read'},
  {id:'tracking-reviews',title:'تاريخ مراجعات الملاحظة',page:'tracking',path:'/alerts/{$alert_id}/reviews',queryfields:[f('$alert_id','معرّف الملاحظة')],permission:'tracking.read'},
  {id:'sahool-context',title:'سياق سهول الاختياري',page:'grazing',path:'/sahool/context',permission:'herd.read'},
  ...[['core','القطيع','herd.read'],['supply','الأعلاف','operations.read'],['tracking','التتبّع','tracking.read']].map(([owner,label,permission])=>
    ({id:`${owner}-outbox`,title:`تسليم أحداث ${label}`,page:'sync',path:`/${owner}/outbox`,permission})),
].map(withReadOptions);

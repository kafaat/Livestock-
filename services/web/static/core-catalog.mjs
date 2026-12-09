// Field metadata mirrors the livestock-core OpenAPI contracts; actor and scope come from the session.
import {withReadOptions} from './read-options.mjs';
const herdWrite = 'herd.write';
const healthWrite = 'health.write';
const herdRead = 'herd.read';
const healthRead = 'health.read';

function field(name, label, kind = 'text', required = true, extra = {}) {
  return { name, label, kind, required, ...extra };
}
function select(name, label, options, required = true) {
  return field(name, label, 'select', required, { options });
}
function optional(name, label, kind = 'text', extra = {}) {
  return field(name, label, kind, false, extra);
}
function nullable(name, label, kind = 'text', help) {
  return optional(name, label, kind, { nullable: true, ...(help ? { help } : {}) });
}
function action(id, title, page, path, fields, permission = herdWrite, build) {
  return { id, title, page, permission, path, fields, ...(build ? { build } : {}) };
}
function collection(id, title, page, path, queryfields = [], permission = herdRead) {
  return withReadOptions({ id, title, page, path, permission, queryfields });
}

const animal = field('animal_id', 'الحيوان', 'animal');
const animalPath = field('$animal_id', 'الحيوان', 'animal');
const group = field('group_id', 'المجموعة', 'group');
const groupPath = field('$group_id', 'المجموعة', 'group');
const recordPath = label => field('$record_id', label);
const speciesOptions = [['goat', 'ماعز'], ['sheep', 'أغنام'], ['cattle', 'أبقار']];
const sexOptions = [['female', 'أنثى'], ['male', 'ذكر'], ['unknown', 'غير معلوم']];
const purposes = [
  ['milk', 'الحليب'], ['meat', 'اللحم'], ['breeding', 'التكاثر'], ['fattening', 'التسمين'],
  ['replacement', 'الإحلال'], ['mixed', 'نشاط مختلط'], ['other', 'غرض آخر'],
];
const species = select('species', 'النوع', speciesOptions);
const sex = select('sex', 'الجنس', sexOptions);
const source = field('source', 'مصدر السجل');
const effective = field('effective_at', 'وقت السريان', 'datetime');
const occurred = field('occurred_at', 'وقت الواقعة', 'datetime');
const observed = field('observed_at', 'وقت القياس', 'datetime');
const expected = field('expected_version', 'النسخة الحالية', 'integer');
const reason = field('reason', 'سبب التغيير');
const description = field('description', 'الوصف المسجّل');
const quantity = field('quantity', 'الكمية المقاسة', 'decimal');
const birthFields = [
  select('mode', 'حالة الميلاد', [['unknown', 'مجهول'], ['known', 'تاريخ معلوم'], ['estimated', 'عمر تقديري']]),
  optional('date', 'تاريخ الميلاد المعلوم', 'date'),
  optional('as_of', 'تاريخ تقدير العمر', 'date'),
  optional('minimum_days', 'أقل عمر تقديري بالأيام', 'integer'),
  optional('maximum_days', 'أعلى عمر تقديري بالأيام', 'integer'),
  optional('source', 'مصدر تقدير العمر'),
];
const birth = field('birth', 'بيانات الميلاد', 'object', true, {
  fields: birthFields, help: 'أدخل التاريخ للميلاد المعلوم، أو مجال العمر وتاريخ التقدير ومصدره للعمر التقديري.',
});
const animalFields = [
  species, sex, optional('tag', 'الوسم المرصود'), nullable('breed', 'السلالة'), birth,
  nullable('dam_id', 'الأم المعلومة', 'animal'), nullable('sire_id', 'الأب المعلوم', 'animal'),
];
const weightFields = [
  quantity, select('unit', 'وحدة الوزن', [['kg', 'كيلوغرام'], ['g', 'غرام']]),
  observed, field('method', 'طريقة القياس'), source,
  select('measurement_basis', 'نوع دليل الوزن', [['measured','مقاس'],['estimated','تقديري'],['unknown','غير محدد']]),
  select('purpose', 'مناسبة الوزن', [['routine','متابعة دورية'],['weaning','فطام'],['sale','بيع'],['other','أخرى']], false),
  optional('calibration_ref', 'مرجع المعايرة أو طريقة التقدير'),
];
const ring = field('ring', 'رؤوس حدود المرعى', 'array', true, {
  help: 'أدخل الرؤوس بالترتيب وكرّر الرأس الأول في النهاية. تُقبل حتى سبع منازل عشرية.',
  fields: [field('longitude', 'خط الطول', 'decimal'), field('latitude', 'خط العرض', 'decimal')],
});
function wirePolygon(values) {
  return { ...values, ring: values.ring.map(point => [point.longitude, point.latitude]) };
}

export const coreActions = [
  action('core-weight-evidence', 'تسجيل وزن ونوع دليله', 'records', '/animals/{$animal_id}/weights', [animalPath, ...weightFields]),
  action('core-tag', 'تسجيل وسم أو إزالته', 'records', '/animals/{$animal_id}/identifiers', [
    animalPath, nullable('tag', 'الوسم الجديد', 'text', 'اتركه فارغاً لتسجيل إزالة الوسم الحالي.'), expected, reason,
  ]),
  action('core-correct', 'تصحيح بيانات الهوية والنسب', 'records', '/animals/{$animal_id}/corrections', [
    animalPath, expected, reason, field('changes', 'الحقول المصححة', 'object', true, { fields: [
      select('species', 'النوع المصحح', speciesOptions, false), select('sex', 'الجنس المصحح', sexOptions, false),
      optional('breed', 'السلالة المصححة'), optional('dam_id', 'الأم المصححة', 'animal'),
      optional('sire_id', 'الأب المصحح', 'animal'), { ...birth, required: false },
    ] }),
  ]),
  action('core-clear-parent', 'تصحيح مرجع نسب غير ثابت', 'records', '/animals/{$animal_id}/corrections', [
    animalPath, expected, reason, select('relation', 'المرجع المراد إزالته', [['dam_id', 'الأم'], ['sire_id', 'الأب']]),
  ], herdWrite, ({ expected_version, reason: why, relation }) => ({ expected_version, reason: why, changes: { [relation]: null } })),
  action('core-lifecycle', 'تغيير الغرض أو حالة الحيوان', 'records', '/animals/{$animal_id}/lifecycle', [
    animalPath, expected, effective, reason, select('purpose', 'الغرض الجديد', purposes, false),
    select('status', 'الحالة الجديدة', [['active', 'موجود في المزرعة'], ['sold', 'مُباع'], ['dead', 'نافق'], ['transferred', 'منقول خارج المزرعة']], false),
  ]),
  action('core-group', 'إنشاء مجموعة وجرد الرؤوس', 'groups', '/groups', [
    field('name', 'اسم المجموعة'), species, effective,
    nullable('counted_headcount', 'عدد الرؤوس من دون هوية فردية', 'integer', 'اكتب صفرًا إذا جرى العد ولم توجد رؤوس غير معرّفة. اترك الحقل فارغاً عند غياب الإحصاء.'),
  ]),
  action('core-move', 'تسجيل انتقال حيوان أو مغادرته المجموعة', 'groups', '/groups/{$group_id}/moves', [
    groupPath, animal, select('direction', 'الحركة', [['enter', 'دخول المجموعة المحددة'], ['leave', 'مغادرة المجموعة المحددة']]),
    expected, field('expected_animal_version', 'نسخة الحيوان', 'integer'), effective,
    nullable('from_group_id', 'المجموعة السابقة', 'group'),
    nullable('expected_source_version', 'نسخة المجموعة السابقة', 'integer', 'للمغادرة اختر المجموعة الحالية واكتب نسختها.'),
  ]),
  action('core-reconcile', 'تعريف أفراد من الجرد العددي', 'groups', '/groups/{$group_id}/reconcile', [
    groupPath, expected, effective, field('animals', 'الأفراد المرصودون من العدد القائم', 'array', true, { fields: animalFields }),
  ]),
  action('core-sample-weight', 'وزن عينة من القطيع', 'groups', '/groups/{$group_id}/sample-weights', [
    groupPath, field('sample_size', 'عدد الرؤوس في العينة', 'integer'),
    { ...quantity, label: 'الوزن الكلي للعينة' }, ...weightFields.slice(1),
  ]),
  action('core-birth', 'تسجيل ولادة مؤكدة ومواليدها', 'records', '/births', [
    field('dam_id', 'الأم التي ولدت', 'animal'), nullable('sire_id', 'الأب المعلوم', 'animal'), occurred, source,
    field('offspring_count', 'عدد المواليد المرصود', 'integer'),
    field('offspring', 'بيانات كل مولود', 'array', true, { fields: [sex, optional('tag', 'الوسم'), optional('breed', 'السلالة')] }),
    optional('reproduction_event_id','مرجع واقعة التناسل أو الموعد المتوقع المرتبط'),
  ]),
  action('core-reproduction', 'تسجيل واقعة تناسل أو فطام', 'records', '/reproduction', [
    animal, select('kind', 'الواقعة', [['mating', 'تزاوج مرصود'], ['pregnancy', 'حمل موثّق سابق'], ['weaning', 'فطام فعلي'],
      ['insemination','تلقيح مسجل'],['pregnancy_exam','فحص حمل موثق'],['expected_birth','موعد ولادة متوقع بمرجع']]),
    optional('mate_id', 'الحيوان الآخر عند التزاوج', 'animal'), occurred, description, source,
    optional('semen_ref','مرجع التلقيح أو مادة التلقيح'),optional('reference','مرجع المستند'),
    select('exam_result','نتيجة فحص الحمل',[['positive','إيجابي'],['negative','سلبي'],['inconclusive','غير حاسم']],false),
    optional('exam_method','طريقة الفحص المسجلة'),optional('related_event_id','معرّف الواقعة السابقة'),
    optional('expected_birth_at','الموعد المتوقع كما ورد في المرجع','datetime'),
  ]),
  action('core-clinical', 'إضافة واقعة إلى السجل الصحي', 'records', '/health/records', [
    animal, select('kind', 'نوع الواقعة', [
      ['observation', 'ملاحظة صحية'], ['case', 'فتح حالة'], ['diagnosis', 'تشخيص بشري موثّق'],
      ['exam','فحص سريري'], ['lab_result','نتيجة مختبر'], ['follow_up','متابعة حالة'],
      ['treatment_plan', 'خطة علاج'], ['administration', 'إعطاء فعلي مسجّل'], ['prevention_plan','خطة وقاية'],
      ['vaccination','تحصين فعلي'], ['quarantine','واقعة عزل'],
    ]), occurred, source, description, optional('case_id', 'معرّف الحالة المرتبطة'),
    optional('related_record_id','مرجع السجل السابق للمتابعة أو إنهاء العزل'),
    select('quarantine_action', 'واقعة العزل', [['start','بدء العزل'],['end','إنهاء العزل']],false),
    optional('sample_ref','مرجع عينة المختبر'), optional('laboratory','اسم المختبر'),
    optional('analyte','العنصر المفحوص'), optional('result_text','النتيجة كما وردت في التقرير'),
    optional('plan_id', 'معرّف خطة العلاج أو الوقاية عند التنفيذ'), optional('product', 'المنتج المسجّل في الخطة أو الإعطاء'),
    optional('quantity', 'الكمية الواردة في السجل', 'decimal'), optional('unit', 'وحدة الكمية المسجّلة'),
    optional('route', 'طريق الإعطاء المسجّل'), optional('product_lot_ref', 'مرجع دفعة المنتج'),
    optional('market', 'السوق المعني'), optional('policy_id', 'مرجع سياسة السحب عند الإعطاء'),
  ], healthWrite),
  action('core-policy', 'توثيق مرجع سياسة سحب', 'records', '/health/withdrawal-policies', [
    species, field('product', 'المنتج'), field('market', 'السوق'), field('version_label', 'إصدار الوثيقة'),
    source, field('qualified_by', 'الجهة المؤهلة'), field('reference', 'مرجع الوثيقة'), effective,
    optional('duration', 'المدة المسجلة في المرجع', 'decimal'),
    select('duration_unit', 'وحدة المدة المسجلة', [['hours','ساعات'],['days','أيام']],false),
  ], healthWrite),
  action('core-withdrawal-review', 'توثيق قرار بشري بالسحب أو الإفراج', 'records', '/health/withdrawal-decisions', [
    field('administration_id','معرّف الإعطاء الفعلي أو التحصين'), expected, nullable('policy_id','مرجع سياسة السحب المؤهلة'),
    select('decision','القرار الموثّق',[['held','استمرار الحجز'],['released','إفراج بقرار المراجع']]),
    field('reviewed_at','وقت المراجعة','datetime'), field('reviewer_qualification_ref','مرجع تأهيل المراجع'),
    field('reference','مرجع القرار الموقّع'), reason, source,
  ],healthWrite),
  action('core-lactation', 'فتح دورة إدرار', 'milk', '/milk/lactations', [
    animal, nullable('birth_id', 'مرجع الولادة الموثقة'), field('started_at', 'بداية الدورة', 'datetime'), source,
  ]),
  action('core-dry-off-plan','تخطيط موعد التجفيف','milk','/milk/lactations/{$record_id}/dry-off-plans',[
    recordPath('معرّف دورة الإدرار'),expected,field('planned_for','الموعد المخطط','datetime'),source,reason,
  ]),
  action('core-lactation-end', 'تسجيل نهاية دورة الإدرار', 'milk', '/milk/lactations/{$record_id}/end', [
    recordPath('معرّف الدورة'), expected, field('ended_at', 'النهاية الفعلية', 'datetime'), optional('plan_id','مرجع خطة التجفيف'),source,
  ]),
  action('core-milk', 'تسجيل قياس الحليب والتصرف فيه', 'milk', '/milk/observations', [
    select('level', 'مستوى القياس', [['individual', 'حيوان'], ['group', 'مجموعة'], ['tank', 'خزان']]),
    field('subject_id', 'معرّف الحيوان أو المجموعة أو الخزان'), quantity,
    select('unit', 'وحدة القياس', [['L', 'لتر'], ['kg', 'كيلوغرام']]),
    field('interval_start', 'بداية فترة القياس', 'datetime'), field('interval_end', 'نهاية الفترة', 'datetime'), source,
    select('disposition', 'التصرف المسجّل', [
      ['produced', 'إنتاج'], ['excluded', 'مستبعد'], ['calf_internal', 'للعجول أو للاستخدام الداخلي'],
      ['delivered', 'تم تسليمه'], ['sold', 'بيع موثّق'],
    ]), optional('disposition_reason', 'سبب الاستبعاد أو التصرف'),optional('disposition_at','وقت التصرف الموثق','datetime'),optional('health_decision_id','مرجع قرار سحب أو إفراج بشري لهذا الحيوان'), optional('calibration_ref', 'مرجع المعايرة'),
    optional('lactation_id', 'دورة الإدرار للقياس الفردي'), select('species', 'النوع عند توفره', speciesOptions, false),
    select('activity', 'النشاط وقت القياس', purposes, false),
  ]),
  action('core-quality', 'تسجيل نتيجة مختبر لعينة حليب', 'milk', '/milk/quality', [
    field('observation_id', 'معرّف قياس الحليب'), field('sample_ref', 'مرجع العينة'), field('laboratory', 'المختبر'),
    field('analyte', 'العنصر المقاس'), field('quantity', 'قيمة النتيجة', 'decimal'), field('unit', 'وحدة النتيجة'), observed, source,
  ]),
  action('core-boundary', 'تسجيل حدود مرعى', 'grazing', '/boundaries', [field('name', 'اسم المرعى'), effective, source, ring], herdWrite, wirePolygon),
  action('core-boundary-revision', 'إضافة إصدار لحدود المرعى', 'grazing', '/boundaries/{$record_id}/versions', [
    recordPath('معرّف الحدود الثابت'), expected, effective, reason, source, ring,
  ], herdWrite, wirePolygon),
  action('core-grazing-plan', 'تسجيل خطة رعي', 'grazing', '/grazing/plans', [
    group, field('pasture', 'المرعى'), field('starts_at', 'البداية المخططة', 'datetime'), field('ends_at', 'النهاية المخططة', 'datetime'),
    source, optional('contract_id','مرجع عقد الرعي'), optional('boundary_id', 'معرّف الحدود الثابت'), optional('boundary_version', 'إصدار الحدود', 'integer'),
    optional('weather_ref', 'مرجع الطقس'), optional('water_ref', 'مرجع الماء'), optional('dry_matter_ref', 'مرجع المادة الجافة'),
  ]),
  action('core-grazing-assignment', 'تسجيل إسناد مؤرخ إلى المرعى', 'grazing', '/grazing/assignments', [
    field('plan_id', 'معرّف خطة الرعي'), effective, field('ends_at', 'نهاية الإسناد', 'datetime'), source,
    optional('observed_headcount','الرؤوس المرصودة','integer'),optional('before_note','ملاحظة قبل الرعي'),optional('after_note','ملاحظة بعد الرعي'),
  ]),
  action('core-grazing-contract','توثيق عقد رعي','grazing','/grazing/contracts',[
    group,field('pasture','المرعى'),field('reference','مرجع العقد'),field('counterparty','الطرف المتعاقد'),
    field('starts_at','بداية مدة العقد','datetime'),field('ends_at','نهاية مدة العقد','datetime'),
    nullable('contracted_headcount','عدد الرؤوس المتفق عليه','integer'),source,
    optional('boundary_id','معرّف الحدود الثابت'),optional('boundary_version','إصدار الحدود','integer'),
  ]),
  action('core-facility','تسجيل حظيرة أو مرفق سقي','grazing','/facilities',[
    select('kind','نوع المرفق',[['housing','حظيرة'],['water','مرفق سقي']]),field('name','اسم المرفق'),
    nullable('capacity_headcount','سعة المرفق بالرؤوس','integer'),effective,source,
  ]),
  action('core-facility-revision','تعديل بيانات المرفق بإصدار مؤرخ','grazing','/facilities/{$record_id}/versions',[
    recordPath('معرّف المرفق الثابت'),expected,field('name','اسم المرفق في الإصدار الجديد'),
    nullable('capacity_headcount','السعة المسجلة بالرؤوس','integer'),effective,reason,source,
  ]),
  action('core-occupancy','تسجيل إشغال الحظيرة','grazing','/housing/occupancies',[
    field('facility_id','معرّف الحظيرة الثابت'),field('facility_version','إصدار الحظيرة وقت الدخول','integer'),
    select('subject_type','نوع الإشغال',[['individual','حيوان'],['group','مجموعة']]),field('subject_id','معرّف الحيوان أو المجموعة'),
    field('starts_at','وقت الدخول','datetime'),nullable('ends_at','وقت الخروج إذا سُجّل','datetime'),
    nullable('observed_headcount','عدد الرؤوس المرصود','integer'),source,
  ]),
  action('core-occupancy-end','تسجيل مغادرة الحظيرة','grazing','/housing/occupancies/{$record_id}/end',[
    recordPath('معرّف سجل الإشغال'),expected,field('ended_at','وقت الخروج الفعلي','datetime'),source,
  ]),
  action('core-water','تسجيل تفقد الماء أو قياسه','grazing','/watering/observations',[
    field('facility_id','معرّف مرفق السقي الثابت'),field('facility_version','إصدار المرفق وقت الرصد','integer'),
    nullable('group_id','المجموعة عند معرفتها','group'),observed,
    select('kind','الواقعة',[['inspection','تفقد المرفق'],['water_provided','ماء مقدّم'],['water_remaining','ماء متبقٍ']]),
    nullable('quantity','الكمية المقاسة','decimal'),
    { ...select('unit','وحدة كمية الماء',[['L','لتر'],['m3','متر مكعب']],false), nullable:true },
    nullable('observed_headcount','عدد الرؤوس المرصود','integer'),field('note','ملاحظة الراصد'),source,
  ]),
  action('core-task', 'تسجيل مهمة عمل', 'grazing', '/tasks', [
    field('title', 'المهمة'), field('due_at', 'موعد الاستحقاق', 'datetime'), source, optional('plan_id', 'معرّف الخطة المرتبطة'),
  ]),
  action('core-execution', 'تسجيل تنفيذ مهمة', 'grazing', '/tasks/{$record_id}/executions', [
    recordPath('معرّف المهمة'), occurred, source, select('outcome', 'النتيجة', [['completed', 'مكتمل'], ['partial', 'جزئي'], ['failed', 'تعذر التنفيذ']]),
    field('note', 'ملاحظة التنفيذ'),
  ]),
  action('core-grant','منح مشاركة مؤرخة لحيوان أو مهمة','sharing','/sharing/grants',[
    field('grantee_id','معرّف عضو المزرعة'),select('resource_type','السجل المشارك',[['animal','حيوان'],['task','مهمة']]),
    field('resource_id','معرّف السجل'),field('valid_from','بداية الصلاحية','datetime'),
    field('valid_until','نهاية الصلاحية','datetime'),field('can_execute','السماح بتنفيذ المهمة','boolean',false),field('can_locate','السماح بموقع هذا الحيوان','boolean',false),source,optional('reason','سبب المنح'),
  ],'sharing.manage'),
  action('core-revoke','إلغاء منحة مشاركة','sharing','/sharing/grants/{$record_id}/revoke',[
    recordPath('معرّف المنحة'),expected,reason,
  ],'sharing.manage'),
  action('core-shared-execution','توثيق تنفيذ مهمة مشتركة','sharing','/shared/tasks/{$record_id}/executions',[
    recordPath('معرّف المهمة المشتركة'),occurred,source,select('outcome','النتيجة',[['completed','مكتمل'],['partial','جزئي'],['failed','تعذر التنفيذ']]),
    field('note','ملاحظة التنفيذ'),
  ],'shared.execute'),
  action('core-attachment', 'إرفاق دليل ميداني', 'evidence', '/attachments', [
    select('resource_type', 'نوع السجل', [['animal', 'حيوان'], ['group', 'مجموعة'], ['task', 'مهمة']]),
    field('resource_id', 'معرّف السجل'), field('file', 'ملف الدليل', 'file', true, {
      help: 'ملف نصي UTF-8 أو صورة PNG أو JPEG أو صوت WAV، حتى ٢ ميبيبايت.',
    }),
  ]),
];

export const coreCollections = [
  collection('core-groups-list', 'المجموعات وأعداد الرؤوس', 'groups', '/groups'),
  collection('core-count', 'جرد المزرعة الحالي', 'groups', '/headcount'),
  collection('core-snapshot', 'عضوية مجموعة في وقت محدد', 'groups', '/groups/{$group_id}/snapshot', [
    groupPath, optional('as_of', 'وقت الاستعلام التاريخي', 'datetime'),
  ]),
  collection('core-samples', 'قياسات وزن العينات', 'groups', '/groups/{$group_id}/sample-weights', [groupPath]),
  collection('core-animal-detail', 'تفاصيل الحيوان', 'records', '/animals/{$animal_id}', [animalPath]),
  collection('core-history', 'سجل هوية الحيوان وعضويته', 'records', '/animals/{$animal_id}/history', [animalPath]),
  collection('core-weights', 'قياسات وزن الحيوان وأدلتها', 'records', '/animals/{$animal_id}/weights', [animalPath]),
  collection('core-growth', 'تغير وزن الحيوان بين قياسين', 'records', '/animals/{$animal_id}/growth', [
    animalPath, field('first_weight_id', 'معرّف القياس الأول'), field('last_weight_id', 'معرّف القياس الأخير'),
  ]),
  collection('core-births-list', 'الولادات المؤكدة', 'records', '/births'),
  collection('core-reproduction-list', 'الوقائع التناسلية والفطام', 'records', '/reproduction'),
  collection('core-health-list', 'السجل الصحي', 'records', '/health/records', [], healthRead),
  collection('core-policy-list', 'المراجع المؤهلة لسياسات السحب', 'records', '/health/withdrawal-policies', [], healthRead),
  collection('core-clinical-detail','تفاصيل الواقعة السريرية','records','/health/records/{$record_id}',[recordPath('معرّف الواقعة')],healthRead),
  collection('core-withdrawal-decisions','سجل قرارات السحب والإفراج','records','/health/withdrawal-decisions',[],healthRead),
  collection('core-contracts','عقود الرعي','grazing','/grazing/contracts'),
  collection('core-facilities','الحظائر ومرافق السقي','grazing','/facilities'),
  collection('core-facilities-history','إصدارات المرفق','grazing','/facilities/{$record_id}/versions',[recordPath('معرّف المرفق الثابت')]),
  collection('core-housing','الفترات المؤرخة لإشغال الحظائر','grazing','/housing/occupancies'),
  collection('core-water-observations','ملاحظات السقي وقياساته','grazing','/watering/observations'),
  collection('core-milk-list', 'قياسات الحليب المسجّلة', 'milk', '/milk/observations'),
  collection('core-cycles', 'دورات الإدرار ونهاياتها', 'milk', '/milk/lactations'),
  collection('core-dry-off-plans','خطط التجفيف لدورة الإدرار','milk','/milk/lactations/{$record_id}/dry-off-plans',[recordPath('معرّف دورة الإدرار')]),
  collection('core-quality-list', 'نتائج عينات الحليب', 'milk', '/milk/quality'),
  collection('core-boundaries', 'أحدث حدود المراعي', 'grazing', '/boundaries'),
  collection('core-boundary-history', 'إصدارات حدود المرعى', 'grazing', '/boundaries/{$record_id}/versions', [recordPath('معرّف الحدود الثابت')]),
  collection('core-boundary-at', 'حدود المرعى السارية في وقت محدد', 'grazing', '/boundaries/{$record_id}/at', [recordPath('معرّف الحدود الثابت'), field('at', 'وقت الرصد أو الواقعة', 'datetime')]),
  collection('core-plans', 'خطط الرعي', 'grazing', '/grazing/plans'),
  collection('core-assignments', 'إسنادات المراعي المؤرخة', 'grazing', '/grazing/assignments'),
  collection('core-tasks', 'مهام العمل', 'grazing', '/tasks'),
  collection('core-executions', 'وقائع تنفيذ المهمة', 'grazing', '/tasks/{$record_id}/executions', [recordPath('معرّف المهمة')]),
  collection('core-shares','المنح وحالتها الحالية','sharing','/sharing/grants',[],'sharing.manage'),
  collection('core-shared-animals','الحيوانات المشتركة معي','sharing','/shared/animals',[],'shared.read'),
  collection('core-shared-tasks','المهام المشتركة معي','sharing','/shared/tasks',[],'shared.read'),
  collection('shared-map','المواقع المصرح بمشاركتها معي','sharing','/shared/map',[],'shared.read'),
  collection('core-files', 'المرفقات وبصماتها', 'evidence', '/attachments'),
];

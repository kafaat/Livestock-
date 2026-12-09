/** Arabic structured domain forms and evidence readers, backed by admitted BFF routes. */
import {coreActions,coreCollections} from './core-catalog.mjs';
import {operationActions,operationCollections} from './operations-catalog.mjs';
import {completionActions,completionCollections} from './completion-catalog.mjs';
import {continuationActions,continuationCollections} from './continuation-catalog.mjs';
import {element,button,table,empty,speciesNames} from './ui.mjs';
import {InputError,asciiDigits,calendarDate,localDateTimeToOffset} from './serialization.mjs';
import {friendlyError} from './api.mjs';

export const domainPages={groups:'المجموعات والجرد',records:'الحياة والصحة',milk:'الحليب والجودة',nutrition:'التغذية والمخزون',grazing:'المراعي والعمل',tracking:'الرصد والمواقع',finance:'المال والتغطية',evidence:'الأدلة والمرفقات',sync:'تسليم الأحداث',sharing:'المشاركة المحددة',assistant:'تفسير الأدلة'};
export const actions=[...coreActions,...operationActions,...completionActions,...continuationActions];
export const collections=[...coreCollections,...operationCollections,...completionCollections,...continuationCollections];
const allowed=(item,ctx)=>ctx.can(item.permission)&&(item.permissions||[]).every(permission=>ctx.can(permission));
const labels={id:'معرّف السجل',animal_id:'الحيوان',farm_id:'المزرعة',version:'الإصدار',recorded_at:'وقت التسجيل',recorded_by:'المسجل',
  occurred_at:'وقت الواقعة',observed_at:'وقت الرصد',effective_at:'وقت السريان',source:'المصدر',source_reference:'مرجع المصدر',
  status:'الحالة',state:'الحالة',items:'السجلات',coverage:'تغطية المصادر',reason:'السبب',receipt:'إيصال التسليم',
  acknowledged_at:'وقت تأكيد التسليم',last_failure:'آخر تعذر',attempts:'محاولات التسليم',envelope:'الحدث المحفوظ',
  species:'النوع',activity:'النشاط',currently_assigned:'الحيوانات المخصصة حاليًا',located_animals:'لها موقع ضمن المخصصة حاليًا',
  historically_located_animals:'الحيوانات التي لها رصد تاريخي',recently_located_animals:'رصد حديث ضمن المخصصة',farm_total:'إجمالي المزرعة',
  complete:'اكتمال التغطية',latitude:'خط العرض',longitude:'خط الطول',accuracy_m:'دقة الموقع بالأمتار',age_seconds:'عمر الرصد بالثواني',
  stale_after_seconds:'حد تقادم الرصد بالثواني',as_of:'وقت الاستعلام',motion_state:'حالة الحركة',control_qualified:'مؤهل للتحكم الفعلي',
  qualification_status:'حالة توثيق نطاق الرصد',qualified_species:'الأنواع المسجلة للرصد',
  boundary_id:'معرّف حدود المرعى المرجعية',boundary_version:'إصدار الحدود وقت الرصد',boundary_snapshot:'نسخة الحدود المحفوظة وقت إدخال القياس',
  boundary_at_assignment:'الحدود السارية عند التخصيص',boundary_status:'حالة مرجع الحدود',boundary_resolved_at:'وقت التحقق من نسخة الحدود',boundary_assessment:'تقييم الموقع بالنسبة للحدود',
  clinical_diagnosis:'التشخيص السريري',latest_review:'آخر مراجعة',source_sequence:'تسلسل المصدر',event_type:'نوع الواقعة',
  counted_headcount:'الرؤوس غير المعرّفة المعدودة',identified_headcount:'الأفراد المعرّفون',total_headcount:'إجمالي الرؤوس',
  amount:'المبلغ',currency:'العملة',cash_collected:'المحصّل نقدًا',invoiced:'المفوتر',sales:'المبيعات المسجلة',
  acquisition_cost:'تكلفة الشراء',feed_expense:'مصروف العلف',by_currency:'حسب العملة',by_species_activity:'حسب النوع والنشاط',
  source_generated_at:'وقت إنشاء حزمة المصدر',fetched_at:'وقت القراءة من المصدر',stale:'نسخة قديمة',context:'السياق',
  produced:'منتج',excluded:'مستبعد',calf_internal:'استخدام داخلي',disposition:'التصرف المسجل',unit:'الوحدة',quantity:'الكمية',
  sha256:'بصمة الملف',size_bytes:'حجم الملف بالبايت',media_type:'نوع الملف',resource_type:'نوع السجل',resource_id:'معرّف السجل المرتبط',
  accounted_quantity:'الكمية الموزعة على التصرفات',unaccounted_quantity:'الكمية غير المفسرة',produced_quantity:'كمية الإنتاج المصححة',
  effective_quantity:'الكمية بعد التصحيح',original_quantity:'الكمية الأصلية',corrections:'التصحيحات',reconciliation_status:'حالة المصالحة',
  gain_kg:'الزيادة في الوزن بالكيلوغرام',cost_per_kg_gain:'تكلفة العلف الموثقة لكل كغ نمو',documented_feed_expense:'مصروف العلف الموثق',
  consumed_kg:'الاستهلاك وفق القياسات',consumed_dm_kg:'المادة الجافة المستهلكة',feed_conversion_dm_kg_per_kg_gain:'كغ مادة جافة لكل كغ نمو',
  denominator:'مقام المؤشر',provenance:'مراجع الأدلة',reasons:'أسباب عدم الحسم',missing_intervals:'الفترات الناقصة',overlapping_intervals:'الفترات المتداخلة',
  exam_status:'حالة دليل فحص الحمل',latest_exam:'آخر فحص مسجل',expected_births:'مواعيد ولادة متوقعة',confirmed_births:'ولادات مؤكدة',
  latest_exams:'الفحوص المتزامنة',record_id:'معرّف السجل',session_id:'معرّف جلسة الحليب',
  documented_session_cost:'تكلفة الجلسة الموثقة',allocated_cost_as_recorded:'التكلفة المخصصة عند التسجيل',cost_per_unit:'التكلفة الموثقة للوحدة',
  excluded_quantity:'كمية الحليب المستبعدة',calf_internal_quantity:'كمية الاستخدام الداخلي',excluded_milk_cost:'تكلفة الحليب المستبعد',
  calf_internal_cost:'تكلفة الحليب للاستخدام الداخلي',unaccounted_disposition_cost:'تكلفة الكمية غير المفسرة',by_disposition:'حسب التصرف النهائي',
  dispositions_complete:'اكتمال توزيع كمية الجلسة',complete_production_costs_verified:'توثيق جميع تكاليف الإنتاج',
  net_profit:'صافي الربح',cost_scope:'نطاق التكلفة المحتسبة',measurement_level:'مستوى القياس',animal_count:'عدد الحيوانات في المقام',
  plans:'خطط الرعي',plan_id:'معرّف الخطة',execution:'أدلة التنفيذ',completed_tasks:'المهام المسجلة كمكتملة',
  actual_grazing_duration_seconds:'مدة الرعي المرصودة بالثواني',missing_inputs:'المراجع المفقودة',missing_evidence:'أدلة لم تسجل',
  allocation_ids:'مراجع تخصيص التكلفة',allocation_reviews:'تخصيصات تحتاج مراجعة',execution_ids:'مراجع تنفيذ المهام',
  direct_expense:'مصروف مباشر',allocated_expense:'مصروف مخصص',unattributed_expense:'مصروف بلا إسناد مؤهل',documented_expense:'إجمالي المصروف الموثق',
  feeding_by_species_activity:'التغذية حسب النوع والنشاط',costs_by_species_activity:'التكلفة حسب النوع والنشاط',expense_sources:'مراجع المصروف',
  session_version:'إصدار مصالحة الجلسة',milk_correction_ids:'مراجع تصحيح الحليب',source_correction_ids:'مراجع تصحيح المصروف',
  category:'نوع المتابعة',visibility:'نطاق إتاحة المهمة',source_kind:'نوع مصدر الملاحظة',source_id:'معرّف الملاحظة الأصلية',
  source_snapshot:'المصدر كما تحقق منه المالك وقت الفتح',captured_at:'وقت التحقق من نسخة المصدر',
  case_id:'حالة المتابعة',health_case_id:'الحالة الصحية المرتبطة',follow_up_case_id:'المتابعة التي أنشأت المهمة',
  health_record_id:'الواقعة الصحية المرتبطة',task_id:'معرّف المهمة',task:'المهمة المرتبطة',task_outcome:'نتيجة تنفيذ المهمة',
  latest_outcome:'آخر نتيجة بشرية',execution_id:'واقعة تنفيذ المهمة',basis:'أساس السجل',
  recorded_sales:'المبيعات المسجلة',recorded_invoices:'الفواتير المسجلة',recorded_revenue:'الإيراد وفق الأساس المحدد',
  revenue_basis:'أساس الإيراد',documented_contribution:'الهامش من السجلات المحددة',contribution_status:'حالة حساب الهامش',
  contribution_scope:'نطاق الهامش المحسوب',contribution_reasons:'أسباب عدم حسم الهامش',financial_sources:'مراجع المستندات المالية',
  financial_record_counts:'أعداد السجلات المالية',reversed_record_counts:'السجلات المعكوسة',net_amount:'المبلغ بعد العكس',
  reversal_id:'مرجع عكس السجل',reversed_at:'وقت العكس',unattributed_evidence:'أدلة لم يثبت إسنادها للنوع أو النشاط',
  milk_by_species_activity:'قياسات الحليب مفصولة بالنوع والنشاط والمستوى والوحدة',
  sum_documented_produced_quantity:'مجموع كميات الجلسات المسجلة في هذا المستوى',
  sum_documented_unaccounted_quantity:'مجموع الكمية غير المفسرة في الجلسات',documented_dispositions:'التصرفات المسجلة بالكميات',
  verified_unique_farm_production:'إنتاج المزرعة الفريد المثبت',additive_across_measurement_levels:'يجوز جمع مستويات القياس',
  quantity_scope:'نطاق مجموع الكميات',session_count:'عدد الجلسات المسجلة',sessions:'أدلة الجلسات',
  headcounts_additive:'يجوز جمع أعداد رؤوس المشاهدات',per_head_production:'الإنتاج المثبت للرأس',recognizes_revenue:'يثبت إيرادًا ماليًا',
  full_operating_costs_verified:'توثيق كامل مصروفات التشغيل',full_revenues_verified:'توثيق كامل الإيرادات',
  distinct_selected_expense_sources:'عدد مصادر المصروف الفريدة',unattributed_source_count:'عدد مصادر المصروف بلا إسناد',
  unattributed_financial_record_count:'عدد السجلات المالية بلا إسناد',pending_tail_sequences:'أحداث مصدر لم يصل تأكيدها بعد'};
const values={goat:'ماعز',sheep:'أغنام',cattle:'أبقار',unknown:'غير معلوم',recent:'حديث',stale:'متقادم',
  administrative_reference:'مرجع إداري؛ لا يثبت تطبيق الحدود',not_evaluated:'لم يقيّم الموقع بالنسبة للحدود',
  awaiting_review:'بانتظار المراجعة',reviewed:'تمت المراجعة',operator_import:'إدخال يدوي موثّق',
  operator_declared_observation_only:'نطاق رصد سجّله المشغّل؛ لا يثبت تأهيل التحكم',current_response:'استجابة من المصدر',cached_stale:'نسخة محفوظة قديمة',
  unavailable:'غير متاح',unconfigured:'الربط غير مفعّل',incomplete:'غير مكتمل',complete:'مكتمل',
  active:'فعّال',voided:'مبطل',produced:'منتج',sold:'مباع',excluded:'مستبعد',calf_internal:'استخدام داخلي',delivered:'مسلّم',
  computed:'محسوب من الأدلة المحددة',undetermined:'غير محسوم',not_recorded:'لا يوجد سجل',conflicting:'أدلة متعارضة',recorded:'مسجّل',
  measured_mass_balance:'محسوب من قياسات الكتلة',estimated:'تقديري',complete_interval:'توثيق الفترة كاملة',partial:'تغطية جزئية',
  positive:'نتيجة إيجابية مسجلة',negative:'نتيجة سلبية مسجلة',inconclusive:'نتيجة غير حاسمة',dairy:'إنتاج الحليب',
  documented_evidence:'الأدلة المسجلة للفترة',incomplete_source_coverage:'تغطية المصادر غير مكتملة',individual:'حيوان واحد',group:'مجموعة',tank:'خزان',
  maintenance:'المحافظة',fattening:'التسمين',breeding:'التكاثر',meat:'اللحم',calf_rearing:'تربية العجول',mixed:'مختلط',
  general:'عامة',clinical:'سريرية',tracking_alert:'تنبيه رصد',health_observation:'ملاحظة صحية',
  explicit_human_follow_up:'قرار متابعة بشري مسجل',explicit_human_outcome:'نتيجة بشرية مسجلة',
  open:'مفتوحة',closed:'مغلقة',uncertain:'غير محسومة',resolved:'حسم بشري مسجل',needs_follow_up:'تحتاج متابعة إضافية',
  referred:'إحالة مسجلة',dismissed:'استبعاد بشري موثق',completed:'تنفيذ مسجل كمكتمل',failed:'لم تنجح المهمة',
  documented_subset:'السجلات الموثقة ضمن الفترة',documented_subset_requires_attribution_review:'سجلات تحتاج مراجعة الإسناد',
  computed_documented_subset:'محسوب من السجلات المحددة فقط',sale:'بيع',invoice:'فاتورة',collection:'تحصيل',
  selected_documented_revenue_less_selected_confirmed_expenses:'الإيراد المسجل المختار ناقص المصروف المؤكد المختار',
  sum_of_documented_sessions_not_verified_farm_total:'مجموع الجلسات المسجلة؛ إجمالي المزرعة الفريد غير مثبت',
  multiple_measurement_levels:'توجد مستويات قياس متعددة؛ لا تجمع كإنتاج واحد',multiple_units_not_converted:'وحدات متعددة محفوظة دون تحويل',
  overlapping_session_intervals:'فترات جلسات متداخلة',session_crosses_report_period:'الجلسة تتجاوز حدود فترة التقرير',
  recorded_revenue_missing:'لم يسجل إيراد وفق الأساس المحدد',confirmed_expense_missing:'لم يثبت مصروف لهذه القراءة',
  unresolved_dimension_attribution:'إسناد النوع أو النشاط غير محسوم',supply_projection_incomplete:'لم يكتمل تأكيد أحداث المخزون',
  allocation_requires_review:'تخصيص تكلفة يحتاج مراجعة',unmatched_cost_corrections:'تصحيحات مصروف لم تطابق أصلها'};
function collectLabels(fields){for(const f of fields||[]){if(!f.name.startsWith('$'))labels[f.name]??=f.label;collectLabels(f.fields);}}
actions.forEach(a=>collectLabels(a.fields));

export function scalarValue(def,value){
  if(def.kind==='boolean')return Boolean(value);
  const text=String(value??'').trim();
  if(!text){if(def.required)throw new InputError(def.name,`أدخل ${def.label}.`);return def.nullable?null:undefined;}
  if(def.kind==='integer'){
    const raw=asciiDigits(text);if(!/^\d+$/.test(raw)||!Number.isSafeInteger(Number(raw)))throw new InputError(def.name,`أدخل عددًا صحيحًا صالحًا في ${def.label}.`);
    return Number(raw);
  }
  if(def.kind==='decimal'){
    const raw=asciiDigits(text);if(raw.length>128||!/^[-+]?\d+(?:\.\d+)?$/.test(raw))throw new InputError(def.name,`أدخل قيمة عشرية دقيقة في ${def.label} دون أسس أو فواصل آلاف.`);
    const negative=raw.startsWith('-');const [whole,fraction]=raw.replace(/^[-+]/,'').split('.');
    return (negative?'-':'')+whole.replace(/^0+(?=\d)/,'')+(fraction===undefined?'':'.'+fraction);
  }
  if(def.kind==='datetime')return localDateTimeToOffset(text,def.name);
  if(def.kind==='date')return calendarDate(text,def.name);
  if(def.kind==='select'&&!def.options.some(([option])=>String(option)===text))throw new InputError(def.name,'اختر قيمة من القائمة.');
  if(text.length>(def.maxLength||2000))throw new InputError(def.name,`${def.label} أطول من الحد المسموح.`);
  return text;
}

function fillFields(target,defs,context,prefix='domain'){
  const controls=[];
  for(const [index,def] of defs.entries()){
    const id=`${prefix}-${index}-${def.name.replace(/[^\w-]/g,'')}`;
    const wrapper=element(def.kind==='object'||def.kind==='array'?'fieldset':'div','field');
    const label=element(def.kind==='object'||def.kind==='array'?'legend':'label','',`${def.label}${def.required?' *':''}`);
    if(label.tagName==='LABEL')label.htmlFor=id;
    wrapper.append(label);target.append(wrapper);
    if(def.help)wrapper.append(element('p','caption',def.help));
    if(def.kind==='object'){
      let enabled=null;
      if(!def.required){enabled=element('input');enabled.type='checkbox';enabled.id=id;const toggle=element('label','check-label','إدخال هذه البيانات');toggle.prepend(enabled);wrapper.append(toggle);}
      const box=element('div','form-grid');wrapper.append(box);
      const children=fillFields(box,def.fields||[],context,id);
      if(enabled){box.hidden=true;enabled.addEventListener('change',()=>{box.hidden=!enabled.checked;box.querySelectorAll('input,select,textarea').forEach(node=>{node.disabled=!enabled.checked;});});box.querySelectorAll('input,select,textarea').forEach(node=>{node.disabled=true;});}
      controls.push({def,read:async()=>enabled&&!enabled.checked?(def.nullable?null:undefined):readFields(children)});
      continue;
    }
    if(def.kind==='array'){
      const rows=[];const box=element('div','repeat-rows');wrapper.append(box);
      function add(){
        if(rows.length>=100)return;
        const row=element('div','repeat-row');const children=fillFields(row,def.fields||[],context,`${id}-${crypto.randomUUID()}`);
        const record={row,children};rows.push(record);
        row.append(button('إزالة هذا السطر',()=>{rows.splice(rows.indexOf(record),1);row.remove();},'quiet small'));
        box.append(row);
      }
      wrapper.append(button('إضافة سطر',add,'secondary small'));if(def.required)add();
      controls.push({def,read:async()=>{if(def.required&&!rows.length)throw new InputError(def.name,`أضف سجلًا في ${def.label}.`);return Promise.all(rows.map(row=>readFields(row.children)));}});
      continue;
    }
    let control;
    if(['group','animal'].includes(def.kind)){
      control=element('input');control.type='text';control.setAttribute('list',`${id}-choices`);control.autocomplete='off';
      const suggestions=element('datalist');suggestions.id=`${id}-choices`;
      for(const record of (def.kind==='group'?context.groups:context.animals)||[]){const option=element('option');option.value=record.id;option.label=`${record.name||record.tag||record.id} · ${speciesNames[record.species]||record.species}`;suggestions.append(option);}
      wrapper.append(suggestions,element('p','caption','اختر من المقترحات أو أدخل المعرّف الثابت من السجل. يتحقق الخادم من المزرعة والصلاحية عند الإرسال.'));
    }else if(['select','multiselect'].includes(def.kind)){
      control=element('select');control.multiple=def.kind==='multiselect';
      if(!control.multiple){const blank=element('option','','اختر…');blank.value='';control.append(blank);}
      const choices=def.kind==='animal'?context.animals.map(a=>[a.id,`${a.tag||a.id} · ${speciesNames[a.species]||a.species}`]):
        def.kind==='group'?context.groups.map(g=>[g.id,`${g.name} · ${speciesNames[g.species]||g.species}`]):def.options;
      for(const [value,title] of choices||[]){const node=element('option','',title);node.value=String(value);control.append(node);}
    }else{
      control=element('input');
      control.type=({datetime:'datetime-local',date:'date',file:'file',boolean:'checkbox'})[def.kind]||'text';
      if(def.kind==='datetime')control.step='1';
      if(def.kind==='decimal'||def.kind==='integer'){control.inputMode='decimal';control.dir='ltr';}
      if(def.kind==='file')control.accept='text/plain,image/png,image/jpeg,audio/wav,audio/x-wav';
    }
    control.id=id;control.name=def.name;control.required=Boolean(def.required)&&def.kind!=='boolean';control.dataset.field=def.name;
    wrapper.append(control);
    controls.push({def,read:async()=>{
      if(def.kind==='file'){
        const file=control.files[0];if(!file){if(def.required)throw new InputError(def.name,'اختر ملف الدليل.');return undefined;}
        if(file.size>2*1024*1024)throw new InputError(def.name,'حجم الدليل يتجاوز ٢ ميبيبايت.');
        const bytes=new Uint8Array(await file.arrayBuffer());let binary='';
        for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
        const media=file.type==='audio/x-wav'?'audio/wav':file.type;
        if(!['text/plain','image/png','image/jpeg','audio/wav'].includes(media))throw new InputError(def.name,'نوع الملف غير مدعوم.');
        return {content_base64:btoa(binary),media_type:media};
      }
      if(def.kind==='multiselect'){
        const selected=[...control.selectedOptions].map(x=>x.value);
        if(def.required&&!selected.length)throw new InputError(def.name,`اختر ${def.label}.`);return selected;
      }
      return scalarValue(def,def.kind==='boolean'?control.checked:control.value);
    }});
  }
  return controls;
}

async function readFields(controls){
  const result={};for(const {def,read} of controls){const value=await read();if(value!==undefined)result[def.name]=value;}return result;
}

// Early feedback for cross-field rules; the owner remains authoritative.
export function validateConditionalFields(id, body){
  const present=k=>body[k]!==undefined&&body[k]!==null&&body[k]!=='';
  const require=(ok,key,message)=>{if(!ok)throw new InputError(key,message);};
  if(id==='core-lifecycle')require(present('purpose')||present('status'),'status','حدد الغرض أو الحالة الجديدة.');
  if(id==='material-movement')require((body.kind==='transfer')===present('to_location')&&(!present('to_location')||body.to_location!==body.from_location),'to_location','النقل يتطلب موقعين مختلفين، ولا يُحدد موقع مستقبل للحركات الأخرى.');
  if(id==='supply-feeding'){
    require(present('animal_id')!==present('group_id'),'animal_id','حدد حيوانًا واحدًا أو مجموعة واحدة.');
    require(['planned','provided','leftover','waste'].some(present),'provided','أدخل قياسًا واحدًا على الأقل.');
    require(present('interval_start')===present('interval_end'),'interval_end','حدد بداية الفترة ونهايتها معًا.');
    if(present('interval_start'))require(present('source'),'source','حدد مصدر قياس الفترة.');
    if(present('coverage')&&body.coverage!=='unknown')require(present('interval_start'),'interval_start','التغطية تتطلب فترة قياس.');
    if(body.measurement_basis==='measured_mass_balance')require(['provided','leftover','waste','source'].every(present),'provided','الميزان المقاس يتطلب المقدّم والباقي والفاقد والمصدر.');
    if(body.feed_issue_ids?.length)require(['animal_id','interval_start','provided'].every(present),'animal_id','ربط الصرف يتطلب حيوانًا وفترة وكمية مقدّمة.');
  }
}

// The wire body a dialog submits: path fields removed, file inlined, the
// action's builder applied, then the cross-field rules checked on that body.
export function buildSubmission(action,raw){
  let payload=Object.fromEntries(Object.entries(raw).filter(([key])=>!key.startsWith('$')));
  if(payload.file){payload={...payload,...payload.file};delete payload.file;}
  if(action.build)payload=action.build(payload,{pathValues:raw});
  validateConditionalFields(action.id,payload);
  return payload;
}

export function bindPath(pattern,fields){
  return pattern.replace(/\{(\$[a-z_]+)\}/g,(_,name)=>{
    if(!fields[name]||!/^[-A-Za-z0-9._]+$/.test(fields[name]))throw new InputError(name,'اختر معرّفًا صالحًا للسجل.');
    return encodeURIComponent(fields[name]);
  });
}

function evidence(value,depth=0){
  if(value===null||value===undefined)return element('span','muted','غير معلوم / غير مسجّل');
  if(typeof value==='boolean')return element('span','',value?'نعم':'لا');
  if(typeof value!=='object')return element('span','',values[value]??String(value));
  if(depth>7)return element('span','muted','سجل مركّب؛ راجع المصدر.');
  if(Array.isArray(value)){
    const list=element('div','evidence-array');
    if(!value.length)list.append(element('span','muted','لا توجد سجلات في هذه القراءة.'));
    for(const entry of value){const card=element('div','evidence-entry');card.append(evidence(entry,depth+1));list.append(card);}return list;
  }
  const list=element('dl','evidence-fields');
  for(const [key,item] of Object.entries(value)){
    const data=element('dd');data.append(evidence(item,depth+1));
    list.append(element('dt','',labels[key]||key.replaceAll('_',' ')),data);
  }
  return list;
}

function explanationView(result){
  const section=element('div','evidence-explanation');
  section.append(element('p','caption',`قراءة من المصادر المأذونة في ${result.as_of||'وقت غير معلوم'}`));
  for(const statement of result.statements||[]){
    const text=element('p','',statement.text_ar||'');
    text.append(element('span','caption',` [${(statement.evidence_ids||[]).join('، ')}]`));section.append(text);
  }
  for(const record of result.evidence||[]){
    const details=element('details','evidence-entry');details.append(element('summary','',`الدليل ${record.id} · ${record.observed_at||'وقت غير مسجل'}`));
    details.append(element('p','caption',`المصدر: ${record.source_reference||'غير مسجل'}`),evidence(record.fields));
    if(typeof record.href==='string'&&record.href.startsWith('/v1/livestock/')){
      const url=new URL(record.href,location.origin);
      if(url.origin===location.origin&&url.searchParams.get('farm_id')===result.farm_id){
        const link=element('a','button secondary small','فتح سجل المصدر');link.href=url.pathname+url.search;link.target='_blank';link.rel='noreferrer';details.append(link);
      }
    }
    section.append(details);
  }
  return section;
}

function coordinateMap(items){
  const points=items.filter(x=>x.latitude!==null&&x.longitude!==null&&Number.isFinite(Number(x.latitude))&&Number.isFinite(Number(x.longitude)));
  if(!points.length)return empty('لا توجد مواقع مرصودة','إسناد جهاز دون قياس موقع يبقى غير معلوم.');
  const box=element('div','coordinate-map');box.append(element('p','caption','مخطط إحداثيات الرصد؛ لا يمثل حدودًا مطبقة أو حركة مؤكدة. النقاط الرمادية رصد متقادم.'));
  const ns='http://www.w3.org/2000/svg';const svg=document.createElementNS(ns,'svg');svg.setAttribute('viewBox','0 0 640 320');svg.setAttribute('role','img');svg.setAttribute('aria-label','مواقع الحيوانات المرصودة');
  const xs=points.map(p=>Number(p.longitude)),ys=points.map(p=>Number(p.latitude));
  const left=Math.min(...xs),bottom=Math.min(...ys),width=Math.max(...xs)-left||.001,height=Math.max(...ys)-bottom||.001;
  for(const p of points){const circle=document.createElementNS(ns,'circle');circle.setAttribute('cx',String(24+(Number(p.longitude)-left)/width*592));circle.setAttribute('cy',String(296-(Number(p.latitude)-bottom)/height*272));circle.setAttribute('r','7');circle.setAttribute('class',p.status==='recent'?'map-recent':'map-stale');
    const title=document.createElementNS(ns,'title');title.textContent=`${p.animal_id} · ${p.observed_at} · ${values[p.status]||p.status}`;circle.append(title);svg.append(circle);}
  box.append(svg);return box;
}

export class DomainWorkbench{
  constructor({context,onSubmit,notify}){
    this.context=context;this.onSubmit=onSubmit;this.notify=notify;this.generation=0;this.currentPage=null;this.lastScope=null;this.results=new Map();
    this.panels=new Map();
    for(const [page,title] of Object.entries(domainPages)){
      const nav=button(title,()=>{},'nav-item');nav.dataset.page=page;document.querySelector('.main-nav').append(nav);
      const section=element('section','page');section.id=`page-${page}`;section.hidden=true;
      const header=element('div','page-header');const heading=element('h1','',title);heading.id=`${page}-title`;header.append(heading);section.append(header);
      if(page==='tracking')section.append(element('p','notice subtle','الموقع والحداثة والدقة أدلة رصد منفصلة. لا تثبت هذه الصفحة تأهيل أجهزة للتحكم أو حالة صحية.'));
      if(page==='nutrition')section.append(element('p','notice subtle','المخطط والمقدّم والباقي والفاقد قياسات مستقلة. الفراغ يبقى غير معلوم ولا يتحول إلى صفر.'));
      if(page==='finance')section.append(element('p','notice subtle','الفاتورة والتحصيل والتكلفة سجلات مستقلة. تُعرض العملات منفصلة ويبيّن التقرير مدى وصول أحداث المصادر.'));
      if(page==='assistant')section.append(element('p','notice subtle','شرح عربي للسجلات المأذونة مع مصادرها وأوقاتها. يحتاج اتصالًا للتحقق من الصلاحية الحالية؛ لا ينشئ تشخيصًا أو قياسًا أو أمر تشغيل.'));
      const actionsBox=element('div','domain-actions');const reads=element('section','panel');const result=element('section','panel domain-result');result.setAttribute('aria-live','polite');
      section.append(actionsBox,reads,result);document.querySelector('#workspace-main').append(section);
      this.panels.set(page,{section,actionsBox,reads,result});
    }
    this.dialog=element('dialog');this.dialog.id='domain-dialog';this.dialog.setAttribute('aria-labelledby','domain-dialog-title');
    document.body.append(this.dialog);
    this.dialog.addEventListener('cancel',e=>{if(this.context().busy)e.preventDefault();});
  }
  invalidate(){this.generation++;this.results.clear();this.lastScope=null;this.currentPage=null;this.dialog.close();for(const p of this.panels.values()){p.result.replaceChildren();p.reads.replaceChildren();}}
  close(){this.dialog.close();}
  setBusy(busy){this.dialog.querySelectorAll('button,input,select,textarea').forEach(control=>{
    if(busy){control.dataset.wasDisabled=String(control.disabled);control.disabled=true;}
    else{control.disabled=control.dataset.wasDisabled==='true';delete control.dataset.wasDisabled;}
  });}
  error(error){if(this.errorBox)this.showError(this.errorBox,error);}
  render(page){
    const ctx=this.context();
    for(const [name,panel] of this.panels){
      panel.section.hidden=name!==page||!ctx.scope;
      const visible=collections.some(c=>c.page===name&&allowed(c,ctx))||actions.some(a=>a.page===name&&allowed(a,ctx));
      document.querySelector(`[data-page="${name}"]`).hidden=!visible;
    }
    if(!domainPages[page]||!ctx.scope)return;
    if(this.lastScope!==ctx.scope){this.invalidate();this.lastScope=ctx.scope;}
    const panel=this.panels.get(page);panel.section.hidden=false;
    panel.actionsBox.replaceChildren(...actions.filter(a=>a.page===page&&allowed(a,ctx)).map(a=>{
      const control=button(a.title,()=>this.open(a),'secondary',ctx.busy||!ctx.storageReady);control.dataset.action=a.id;return control;}));
    if(this.currentPage!==page||!panel.reads.children.length){this.currentPage=page;this.readSelector(page);}
  }
  async fieldContext(){
    const ctx=this.context();let groups=[];
    try{
      const response=ctx.offline?ctx.cached('/groups'):await ctx.api.request(`${ctx.base}/groups`);
      if(this.context().scope!==ctx.scope)return {...ctx,groups:[],animals:[]};
      groups=response.items||[];if(!ctx.offline)ctx.onRead?.('/groups',response,ctx.scope);
    }catch{/* A disabled or missing group read remains explicit empty selection. */}
    return {...ctx,groups,animals:ctx.animals||[]};
  }
  showError(target,error){
    target.replaceChildren(element('p','notice notice-error',friendlyError(error)));
    if(error.details?.fields?.length)target.append(element('p','caption','راجع: '+error.details.fields.map(f=>labels[f.path?.at(-1)]||f.path?.at(-1)).join('، ')));
    if(error.correlationId)target.append(element('p','caption',`معرّف المتابعة: ${error.correlationId}`));
  }
  async open(action){
    const start=this.context();if(start.busy||!allowed(action,start)||!start.storageReady)return;
    const ctx=await this.fieldContext();if(this.context().scope!==start.scope)return;
    this.dialog.replaceChildren();const heading=element('h2','',action.title);heading.id='domain-dialog-title';
    const form=element('form');const fields=element('fieldset');fields.append(element('legend','sr-only',action.title));
    const grid=element('div','form-grid');const controls=fillFields(grid,action.fields,ctx,action.id);fields.append(grid);
    const errorBox=element('div');errorBox.setAttribute('role','alert');this.errorBox=errorBox;
    const save=element('button','button primary','حفظ السجل');save.type='submit';
    const footer=element('div','dialog-actions');footer.append(save,button('إغلاق',()=>this.dialog.close(),'secondary'));
    form.append(fields,errorBox,footer);this.dialog.append(heading,form);this.dialog.showModal();
    form.addEventListener('submit',async event=>{
      event.preventDefault();if(this.context().busy)return;errorBox.replaceChildren();
      try{
        const raw=await readFields(controls);const path=bindPath(action.path,raw);
        const payload=buildSubmission(action,raw);
        const description={slot:`domain:${action.id}:${path}`,path:ctx.base+path,label:action.title,receiptKind:action.receiptKind||'entity',
          permission:action.permission,permissions:action.permissions||[],summary:[['المزرعة',ctx.farmName],...action.fields.filter(f=>!['array','object','file'].includes(f.kind)).map(f=>[f.label,raw[f.name]??'غير مسجّل'])]};
        await this.onSubmit(payload,{scope:ctx.scope,description});
      }catch(error){this.showError(errorBox,error);}
    });
  }
  readSelector(page){
    const panel=this.panels.get(page);const ctx=this.context();panel.reads.replaceChildren();
    const available=collections.filter(c=>c.page===page&&allowed(c,ctx));
    if(!available.length){panel.reads.append(element('p','muted','لا توجد سجلات للقراءة ضمن صلاحياتك.'));return;}
    const title=element('h2','','قراءة السجلات');const select=element('select');select.setAttribute('aria-label','السجل المطلوب');select.dataset.collectionSelect=page;
    for(const c of available){const option=element('option','',c.title);option.value=c.id;select.append(option);}
    const form=element('form');const inputs=element('div','form-grid');const go=element('button','button secondary','عرض السجلات');go.type='submit';form.append(inputs,go);
    panel.reads.append(title,select,form);let controls=[];let selected=available[0];let generation=0;
    const configure=async()=>{
      const mine=++generation;selected=available.find(x=>x.id===select.value);inputs.replaceChildren();
      const queryfields=selected.queryfields||selected.fields||[];
      if(queryfields.length){const fieldCtx=await this.fieldContext();if(mine!==generation||this.context().scope!==ctx.scope)return;controls=fillFields(inputs,queryfields,fieldCtx,selected.id);}
      else controls=[];
      panel.result.replaceChildren();
      if(!queryfields.some(f=>f.required))await this.load(selected,{});
    };
    select.addEventListener('change',configure);
    form.addEventListener('submit',async e=>{e.preventDefault();try{await this.load(selected,await readFields(controls));}catch(error){this.showError(panel.result,error);}});
    configure();
  }
  async load(collection,raw){
    const ctx=this.context();const generation=++this.generation;const panel=this.panels.get(collection.page);
    raw={...raw};if(collection.paging){raw.limit??=50;raw[collection.paging]??=0;}
    const suffix=bindPath(collection.path,raw);const query=new URLSearchParams(Object.entries(raw).filter(([k,v])=>!k.startsWith('$')&&v!==undefined&&v!==null));
    panel.result.replaceChildren(element('p','loading-state','جارٍ قراءة السجلات…'));
    try{
      const requested=suffix+(query.size?'?'+query:'');
      const result=ctx.offline?ctx.cached(requested):await ctx.api.request(ctx.base+requested);
      if(generation!==this.generation||ctx.scope!==this.context().scope||this.currentPage!==collection.page)return;
      if(!ctx.offline)ctx.onRead?.(requested,result,ctx.scope);
      panel.result.replaceChildren(element('h2','',collection.title));
      if(collection.id==='farm-cycle')panel.result.append(element('p','notice notice-warning',
        'هذا التقرير يجمع السجلات الموثقة فقط. المبيعات والفواتير والتحصيل معروضة منفصلة؛ الهامش لا يثبت صافي ربح المزرعة. قياسات الفرد والمجموعة والخزان لا تُجمع كإنتاج واحد.'));
      if(collection.id.startsWith('followup-'))panel.result.append(element('p','caption',
        'فتح المتابعة ونتيجتها قراران بشريان مسجلان. اكتمال المهمة لا يعني حسم الملاحظة أو صحة تشخيص؛ السجلات السريرية تتطلب صلاحية صحية.'));
      if(ctx.offline)panel.result.append(element('p','notice notice-warning','نسخة محفوظة سابقًا. قد تكون السجلات والصلاحيات قد تغيرت؛ لا تمثل حالة المزرعة الحالية.'));
      if(['tracking-map','shared-map'].includes(collection.id))panel.result.append(coordinateMap(result.items||[]));
      panel.result.append(result.mode==='record_based_explanation'?explanationView(result):evidence(result));
      if(collection.id==='core-files'&&!ctx.offline)for(const record of result.items||[]){
        if(typeof record.id!=='string'||!/^[a-f0-9-]{36}$/.test(record.id))continue;
        const link=element('a','button secondary small',`تنزيل الدليل ${record.id.slice(0,8)}`);link.href=ctx.base+'/attachments/'+encodeURIComponent(record.id);link.download='evidence-'+record.id;panel.result.append(link);
      }
      if(collection.paging&&Array.isArray(result.items)){
        const mode=collection.paging,position=Number(raw[mode]),limit=Number(raw.limit);
        const pager=element('div','domain-pagination');pager.setAttribute('aria-label','صفحات السجل');
        const show=next=>{if(this.context().scope===ctx.scope)this.load(collection,{...raw,[mode]:next});};
        pager.append(element('p','caption',mode==='offset'?`الصفحة تبدأ بعد ${position} سجلًا؛ المعروض ${result.items.length} من حد ${limit}.`:`عرض ${result.items.length} حدثًا بعد التسلسل ${position}.`));
        pager.append(button(mode==='offset'?'الصفحة السابقة':'من البداية',()=>show(mode==='offset'?Math.max(0,position-limit):0),'secondary',position<=0));
        const next=mode==='offset'?position+limit:Number(result.items.at(-1)?.envelope?.source_sequence);
        pager.append(button('الصفحة التالية',()=>show(next),'secondary',result.items.length<limit||!Number.isSafeInteger(next)||next<=position));
        panel.result.append(pager);
      }
    }catch(error){if(generation===this.generation&&ctx.scope===this.context().scope)this.showError(panel.result,error);}
  }
  refresh(){if(this.currentPage){const current=this.currentPage;this.currentPage=null;this.render(current);}}
}

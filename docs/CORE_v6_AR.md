# واجهة سجل القطيع

المسار الداخلي لكل عملية أدناه يبدأ بـ `/v1/farms/{farm_id}/`. يستخدم العميل `Authorization: Bearer …` ويرسل مع كل كتابة مفتاح `Idempotency-Key` ثابتاً لكل محاولة للعملية نفسها. يعيد الإنشاء 201، وتعيد المحاولة المطابقة 200 بنفس الإيصال. اختلاف المحتوى أو النسخة يعيد 409. التاريخ والوقت يشملان الإزاحة. تشير الرموز DAM وGROUP وID وPLAN أدناه إلى معرّفات UUID فعلية من إيصالات المزرعة.

| POST | نموذج الحقول (JSON) |
|---|---|
| animals | `{"species":"goat","sex":"female","breed":null,"birth":{"mode":"unknown"},"dam_id":null,"sire_id":null}` |
| animals/ID/identifiers | `{"tag":"G-42","reason":"قراءة الوسم","expected_version":1}`، تقبل قيمة null لإزالة الوسم |
| animals/ID/corrections | `{"expected_version":2,"reason":"تدقيق السجل","changes":{"breed":"محلي","dam_id":null}}` |
| animals/ID/lifecycle | `{"expected_version":3,"reason":"قرار المربي","effective_at":"2026-12-01T10:00:00Z","purpose":"fattening"}`، الحالة الاختيارية active أو sold أو dead أو transferred |
| groups | `{"name":"قطيع أ","species":"goat","counted_headcount":3,"effective_at":"2026-12-01T10:00:00Z"}`، null إذا لم يُحص القطيع |
| groups/GROUP/moves | `{"animal_id":"ID","expected_animal_version":1,"expected_version":1,"from_group_id":null,"expected_source_version":null,"effective_at":"2026-12-02T10:00:00Z"}`، عند النقل تُذكر المجموعة السابقة ونسختها |
| groups/GROUP/reconcile | `{"expected_version":1,"effective_at":"2026-12-02T10:00:00Z","animals":[{"species":"goat","sex":"unknown","breed":null,"birth":{"mode":"unknown"},"dam_id":null,"sire_id":null}]}` |
| births | `{"dam_id":"DAM","sire_id":null,"occurred_at":"2026-12-03T02:15:00Z","offspring_count":1,"offspring":[{"sex":"female","tag":null,"breed":null}],"source":"سجل الولادة"}` |
| reproduction | `{"animal_id":"DAM","kind":"pregnancy","occurred_at":"2026-12-03T02:15:00Z","source":"فحص مسجل","description":"ملاحظة بشرية","mate_id":null}`، الأنواع mating وpregnancy وweaning |
| health/records | `{"animal_id":"ID","kind":"observation","occurred_at":"2026-12-01T10:00:00Z","source":"زيارة","description":"ملاحظة ميدانية"}`، الأنواع observation وcase وdiagnosis وtreatment_plan وadministration. الحقول الاختيارية case_id وplan_id وpolicy_id وproduct وmarket |
| health/withdrawal-policies | `{"species":"goat","product":"P","market":"M","version_label":"V1","source":"وثيقة مؤهلة","qualified_by":"الجهة المختصة","effective_at":"2026-01-01T00:00:00Z","reference":"REF-42"}` |
| milk/observations | `{"level":"tank","subject_id":"tank-A","quantity":"12.50","unit":"L","interval_start":"2026-12-01T06:00:00Z","interval_end":"2026-12-01T07:00:00Z","source":"سجل الخزان","disposition":"produced","calibration_ref":null}`، الوحدات L وkg، والمستويات individual وgroup وtank، والتصرف produced أو excluded أو calf_internal أو delivered أو sold |
| grazing/plans | `{"group_id":"GROUP","pasture":"الشمالي","starts_at":"2026-12-01T06:00:00Z","ends_at":"2026-12-01T10:00:00Z","source":"مخطط المزرعة","weather_ref":null,"water_ref":null,"dry_matter_ref":null}` |
| grazing/assignments | `{"plan_id":"PLAN","effective_at":"2026-12-01T06:00:00Z","ends_at":"2026-12-01T10:00:00Z","source":"مشرف المزرعة"}` |
| tasks | `{"title":"زيارة المرعى","due_at":"2026-12-01T06:00:00Z","source":"مشرف المزرعة","plan_id":null}` |
| tasks/ID/executions | `{"occurred_at":"2026-12-01T06:05:00Z","source":"سجل التنفيذ","outcome":"completed","note":"تمت الزيارة"}` |
| attachments | `{"resource_type":"animal","resource_id":"ID","media_type":"text/plain","content_base64":"bm90ZQ=="}` |
| events:batch | `{"operations":[{"operation_id":"field-op-0001","kind":"births","payload":{"dam_id":"DAM","sire_id":null,"occurred_at":"2026-12-03T02:15:00Z","offspring_count":1,"offspring":[{"sex":"female","tag":null,"breed":null}],"source":"سجل الولادة"}}]}` |

يرجع GET على groups وbirths وreproduction وhealth/records وhealth/withdrawal-policies وmilk/observations وgrazing/plans وgrazing/assignments وtasks وtasks/ID/executions قائمة `{"items":[...]}` مع limit من 1 إلى 100 وoffset من 0. يرجع GET على animals/ID/history تعديلات الهوية والغرض والعضوية. يحسب groups/GROUP/snapshot?as_of=... العدد في الوقت المطلوب. يحتوي الإيصال على group_id وspecies وanimal_ids وcounted_headcount وidentified_headcount وtotal_headcount وcomplete وversion وobserved_at وas_of وsource. عند غياب الإحصاء العددي يبقى total_headcount فارغاً. يعيد headcount إجمالي المزرعة الحالي. يرجع GET على attachments/ID البايتات مع نوع الوسائط وبصمتها. تتطلب السجلات السريرية health.read أو health.write. المرجع الطبي الموثق لا يُنشئ تصريحاً بالبيع أو الاستخدام.

## الوزن والنمو والحدود ودورة الإدرار

يقبل الفرد في weights والعينة في groups/ID/sample-weights الحقل measurement_basis بقيم measured أو estimated أو unknown، ومناسبة الوزن purpose بقيم routine أو weaning أو sale أو other، ومرجع calibration_ref عند توفره. يُسند للعينة وزنها الكلي وعدد رؤوسها ونسخة المجموعة ومقامها التاريخي. يظل نوع الدليل غير معلوم للوزن القديم الذي لم يسجل هذا الحقل. يعيد GET على animals/ID/growth مع first_weight_id وlast_weight_id فرق الكيلوغرامات ومعدل الكيلوغرام/يوم ككسر دقيق numerator وdenominator. لا يعتمد حساب النمو عدداً تقديريًا، أو قياساً مجهول التصنيف، أو طريقتين مختلفتين، أو فترة غير موجبة.

| المسار | مثال جسم POST |
|---|---|
| groups/GROUP/sample-weights | `{"sample_size":2,"quantity":"18.25","unit":"kg","observed_at":"2026-12-01T10:00:00Z","method":"ميزان جماعي","source":"دفتر الوزن","measurement_basis":"measured"}` |
| milk/lactations | `{"animal_id":"DAM","birth_id":null,"started_at":"2026-12-02T06:00:00Z","source":"دفتر الحلب"}` |
| milk/lactations/ID/end | `{"expected_version":1,"ended_at":"2026-12-04T06:00:00Z","source":"إقفال موثق"}` |
| milk/quality | `{"observation_id":"ID","sample_ref":"S-1","laboratory":"L1","analyte":"دهن","quantity":"4.2","unit":"%","observed_at":"2026-12-02T08:30:00Z","source":"تقرير المختبر"}` |
| boundaries | `{"name":"مرعى شمالي","effective_at":"2026-12-01T00:00:00Z","source":"مسح","ring":[["40","20"],["41","20"],["41","21"],["40","20"]]}` |
| boundaries/ID/versions | `{"expected_version":1,"source":"مسح ثان","reason":"تغيير مرصود","effective_at":"2026-12-02T00:00:00Z","ring":[["40","20"],["42","20"],["42","21"],["40","20"]]}` |

يشير boundary_id إلى الهوية المستقرة. لكل إصدار معرّف سجل ووقت سريان. يمثل ring حلقة إدارية واحدة مغلقة ببساطة وبإحداثيات WGS84 مرتبة طولاً ثم عرضاً، بحد 256 رأساً متميزاً وسبع منازل عشرية. ترتبط الخطة اختيارياً بزوج boundary_id وboundary_version الساري عند بدايتها. يدعم سجل الحليب اختيار lactation_id عند قياس الفرد، وdisposition_reason وspecies وactivity إذا وثقت عند القياس. الروابط تظل قابلة للقراءة بعد إقفال الدورة.

## السجل الصحي وقرار السحب

تتاح القراءة المفردة تحت GET health/records/ID بصلاحية health.read، بما فيها kind وanimal_id وproduct وproduct_lot_ref وquantity وunit وroute ووقت الواقعة والفاعل والمصدر. تقبل السجلات أنواع exam وlab_result وfollow_up وprevention_plan وvaccination وquarantine علاوة على الأنواع في الجدول. لنتيجة المختبر حقول sample_ref وlaboratory وanalyte وresult_text مطلوبة. تذكر المتابعة related_record_id؛ يشير إنهاء العزل إلى دخوله المفتوح ويذكر quarantine_action بقيمة end. تذكر بداية العزل start. يمثّل vaccination إعطاء تحصين فعلياً؛ يربط plan_id بخطة الوقاية إن سجلت.

يمكن أن تسجل السياسة duration نصاً عشرياً وduration_unit بقيمة hours أو days. يبقى الحقلان مجهولين معاً إذا لم توردهما الوثيقة. ينشئ المراجع واقعة مستقلة في health/withdrawal-decisions. مثالها `{"administration_id":"ID","expected_version":1,"policy_id":"POLICY","decision":"held","reviewed_at":"2026-12-03T10:00:00Z","reviewer_qualification_ref":"Q-1","reference":"SIGN-1","reason":"مراجعة مسجلة","source":"سجل المراجع"}`. يتطلب قرار released سياسة متوافقة مع النوع والمنتج والسوق وزمن الإعطاء. تحفظ المنظومة الإفادة البشرية وتأهيلها المصرح بهما، وتبقى صلاحية الفترة أو الإفراج الفعلي خاضعة لإثبات الجهة المؤهلة. يظل إيصال الإعطاء الأصلي قابلاً للإعادة بحالته وقت تسجيله. يعرض GET health/withdrawal-decisions تاريخ القرارات بإصداراتها.

## مرافق الإيواء والسقي وعقود الرعي

| المسار | مثال جسم POST |
|---|---|
| facilities | `{"kind":"housing","name":"الحظيرة الشرقية","capacity_headcount":12,"effective_at":"2026-12-01T08:00:00Z","source":"مسح المزرعة"}`؛ نوع مرفق الماء water |
| facilities/ID/versions | `{"expected_version":1,"name":"الحظيرة الشرقية","capacity_headcount":15,"reason":"توسعة","effective_at":"2026-12-03T08:00:00Z","source":"مسح جديد"}` |
| housing/occupancies | `{"facility_id":"ID","facility_version":1,"subject_type":"group","subject_id":"GROUP","starts_at":"2026-12-02T08:00:00Z","ends_at":null,"observed_headcount":null,"source":"دفتر الدخول"}`؛ يقبل الفرد individual |
| housing/occupancies/ID/end | `{"expected_version":1,"ended_at":"2026-12-03T08:00:00Z","source":"دفتر المغادرة"}` |
| watering/observations | `{"facility_id":"ID","facility_version":1,"group_id":null,"observed_at":"2026-12-02T08:00:00Z","kind":"inspection","quantity":null,"unit":null,"observed_headcount":null,"note":"تفقد المرفق","source":"سجل السقي"}` |
| grazing/contracts | `{"group_id":"GROUP","pasture":"الشمالي","counterparty":"تعاونية","reference":"GC-1","starts_at":"2026-12-01T08:00:00Z","ends_at":"2026-12-07T08:00:00Z","contracted_headcount":null,"source":"عقد موقع"}` |

تثبت إشغالات الحظائر الهوية الفردية أو لقطة عضوية المجموعة وقت الدخول. يمنع تداخل الإشغال لنفس الهدف والأفراد المعروفين ويُتحقق من السعة المسجّلة عند الدخول؛ يبقى التقييم غير محسوم إذا غاب عدد يمكن الاعتماد عليه. تسجل كمية ماء مقدّم water_provided أو متبقٍ water_remaining باللتر L أو بالمتر المكعب m3. لا يُستنتج الشرب الفردي من المعروض. تضم الخطة contract_id عند ارتباطها بعقد، وتحفظ واقعة الإسناد plan_id وcontract_id والملاحظات الاختيارية before_note وafter_note والعدد المشاهد observed_headcount.

تتوفر GET للقوائم الجديدة وفق قواعد الصلاحية والصفحات نفسها. يعيد GET facilities وboundaries آخر إصدار لكل هوية، وGET على ID/versions يسرد الإصدارات من الأقدم للأحدث. مرفق الدليل يقبل نص UTF-8 أو PNG أو JPEG أو WAV بصيغة base64، بحد 2 ميبيبايت للبيانات المفكوكة. يتحقق من الترويسة والوسوم الأساسية لنوع الملف، ويعاد التنزيل الخاص مع SHA-256 وnosniff وحالة integrity عند فساد المحتوى.

## ترحيل مخطط SQLite

للقاعدة v5 تُشغّل أداة المالك `services.herd.migration.migrate_v1_to_v2(path)` على نسخة احتياطية. تتأكد من تطابق المخطط القديم المحفوظ من الالتزام 5e2df3b، وتنسخ الحقول الأصلية في معاملة حصرية، ثم تفحص تطابق الصفوف والمفاتيح الأجنبية والمخطط النهائي وسلامة SQLite. يحتفظ كل حيوان بهويته وسجل الوزن والوسم والبيانات الأصلية. إعادة تنفيذ الترحيل على v2 تتحقق من المخطط. تُراجع البنية قبل إتاحة قاعدة موجودة بعد إعادة الإقلاع.

## المشاركة المقيدة

يتحقق POST sharing/grants من عضوية المستفيد الحالية لدى Access في المزرعة نفسها. ينشئ المالك أو المدير منحة مؤرخة مثل `{"grantee_id":"USER","resource_type":"task","resource_id":"TASK","valid_from":"2026-12-01T08:00:00Z","valid_until":"2026-12-08T08:00:00Z","can_execute":true,"source":"اتفاق العمل"}`. تصف فترة الصلاحية بداية شاملة ونهاية مستبعدة. لتوثيق الإلغاء يستخدم POST sharing/grants/ID/revoke مع `{"expected_version":1,"reason":"انتهاء التفويض"}`. تعيد قائمة المنح الحالة والنسخة ودليل الإلغاء عند وجوده، وتتطلب إدارة المنح sharing.manage.

يعرض GET shared/animals حقول التعريف والغرض والحالة للمستفيد الحالي فقط. يعرض GET shared/tasks معرّف المهمة وعنوانها وموعدها وإمكان تنفيذها. يتطلب المساران shared.read. يمكّن shared.execute المستفيد من تسجيل نتيجة المهمة عبر POST shared/tasks/ID/executions عندما تشمل منحة فعالة حق التنفيذ ووقت الواقعة. تسبق مراجعة المنحة الحالية إعادة إيصال محفوظ. تبقى عمليات الإدارة والصحة والمال ومرفقات المزرعة مقيدة بأذونها الأصلية.

تتيح منحة الحيوان الحقل can_locate بقيمة افتراضية false. تعيد shared/animals هذا الإذن صراحة، ويظل إسناد مهمة أو حق قراءة هوية الحيوان مستقلاً عن إذن موقعه.

## التجفيف وربط التصرف بالحليب بمراجعة بشرية

يسجل POST milk/lactations/ID/dry-off-plans موعداً متوقعاً مثل `{"expected_version":1,"planned_for":"2026-12-10T08:00:00Z","source":"خطة المزرعة","reason":"تغيير مخطط"}`. تبقى الدورة مفتوحة ويظل انتهاؤها الفعلي مجهولاً. يسرد GET على المسار نفسه الخطط، ويمكن إسناد الإقفال الفعلي إلى plan_id من الدورة نفسها.

يمكن أن يحمل التصرف الفردي في الحليب health_decision_id وdisposition_at. يتطلب الربط إذن health.read إضافياً وتوافق الحيوان والنوع ووقت القرار والتصرف، وأن يكون القرار المرجعي هو الساري لذلك الإعطاء عند التصرف. يوافق قرار الحجز حال excluded؛ لا يصح ربطه بتسليم أو بيع أو استخدام داخلي. يبقى release_status بقيمة undetermined عند غياب المرجع. تصف referenced_human_hold وreferenced_human_release قرار الإنسان المرجعي لتلك الواقعة فقط. تحفظ واقعة الحليب وحدثها الاقتصادي مقدار المشاهدة ومصدرها؛ لا ينشأ قيد بيع أو تصريح تلقائي من القياس.

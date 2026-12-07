# واجهة الويب المستقلة

تصل واجهة المربي إلى الموارد العامة عبر `/v1/livestock/{resource}?farm_id=…`. تحافظ `/api/farms/{farm_id}/{resource}` على مسار الويب السابق. لكل مورد وطريقة مالك محدد في `services/web/contracts.py`. تتطلب المسارات المعرفات الصحيحة والحقول المعلنة فقط. يحسم مالك البيانات الإذن الحالي لكل طلب.

| المورد | المالك |
|---|---|
| animals وما يتبعه من weights وidentifiers وcorrections وlifecycle وhistory وgrowth، وgroups وما يتبعه من moves وreconcile وsnapshot وsample-weights وheadcount | القطيع |
| births وreproduction وhealth/records وhealth/withdrawal-policies وmilk/observations وmilk/lactations وmilk/quality وgrazing-plans وgrazing/assignments وtasks وboundaries وattachments وevents:batch | القطيع |
| feed-lots وحركاتها، feed-issues وإلغاؤها، cost-summary وrations وإصداراتها وfeedings | الإمداد |
| devices وdevice-assignments وtelemetry:batch وtelemetry وmap وalerts ومراجعاتها، وcommands | التتبع |
| financial-records وعكسها وreports/summary | الاقتصاد |
| core/outbox أو supply/outbox أو tracking/outbox مع POST إلى dispatch | قاعدة المنتج المعني |
| sahool/context | المحول الاختياري. تعطل المحول يبقي جاهزية التشغيل المستقل منفصلة. |

يقبل أمر الإنشاء جسم الخدمة نفسه، وله حقل gateway اختياري operation_id. يطابقه رأس Idempotency-Key عند وجود الاثنين وإلا يعاد 409. تمرر البوابة باقي الجسم بما فيه الحقول الصريحة والقيم null. يظل اختلاف المحتوى عند إعادة نفس الأمر خاضعًا لعقد المالك. يلزم الأصل المضبوط وJSON والجلسة المحلية وX-CSRF-Token للكتابة. لا تمنح رؤوس المستخدم أو المستأجر من المتصفح أي سلطة. يمكن للطابور إرسال X-Operation-Actor وX-Operation-Tenant معًا لتأكيد هوية النية القديمة؛ ترفض البوابة اختلافهما عن الجلسة الحالية برمز OPERATION_SCOPE_CHANGED. يمر X-Correlation-ID الموثق إلى الخدمة المالكة.

في المسار التالي تقرأ الواجهة لقطة مجموعة عند تاريخ محدد، وتحفظ الإزاحة الزمنية عند ترميز الاستعلام.

```text
GET /v1/livestock/groups/22222222-2222-4222-8222-222222222222/snapshot?farm_id=farm-a&as_of=2026-01-03T08%3A00%3A00%2B00%3A00
```

يعرض GET /api/oidc/config تفعيل الدخول الموحد. يبدأ POST /api/oidc/start مع جسم {} من أصل التطبيق، ويعيد عنوان التفويض ومدة الصلاحية. يبقى رابط المتصفح داخل ملف تعريف ارتباط HttpOnly، مع SameSite=Lax وSecure في HTTPS ولمدة خمس دقائق. يفحص GET /api/oidc/callback الكود والحالة والرابط، ثم تطابق خدمة الهوية التدفق والتوقيع وربط الحساب. ينشئ النجاح جلسة محلية HttpOnly SameSite=Strict ويعيد 303 إلى الجذر الثابت /. يمسح الرد ملف الربط عند النجاح والفشل. تعطيل سجل استعلامات الوصول على خادم الويب يحمي الكود المؤقت عند بوابة الدخول.

تقبل طلبات JSON حتى 65536 بايت، ويقبل مسار رفع المرفق المحدد حتى 3 MiB من JSON مع حد المالك للملف 2 MiB. تتحقق البوابة من الحجم أثناء القراءة وبصمة الملف ومن أن نوعه text/plain أو image/png أو image/jpeg أو audio/wav عند التنزيل. ترسل الملف كمرفق باسم ثابت وبتعليمات private, no-store. لا تنقل ملفات تعريف الارتباط الصادرة عن الخدمات الداخلية. الوجهات أصول HTTP(S) ثابتة، مع مدد اتصال وحدود استجابة ومنع إعادة التوجيه. يعاد 503 عند غياب خدمة اختيارية أو عدم تأكد النتيجة بعد انقطاع، ويمكن إعادة الأمر بمفتاحه الأصلي.

تشمل البوابة كذلك موارد facilities وhousing/occupancies وwatering/observations وgrazing/contracts وhealth/withdrawal-decisions وقراءة health/records/{id}. وتوفر material-lots وحركات مواقعها وmaterial-reconciliations وعمليات التصحيح والمطابقة، مع allocation-policies وcost-allocations وreports/period. يقدم GET /sw.js ملف عامل الواجهة المحلي الثابت برأس Service-Worker-Allowed للنطاق /. يحدد كود العامل سياسة التخزين.

تتوفر sharing/grants وsharing/grants/{id}/revoke لإدارة المنح، وshared/animals وshared/tasks وshared/tasks/{id}/executions للمشاركة المقيدة، وshared/map من التتبع. يعاد تقييم المنحة ودورها عند مالك المسار. لا توسع البوابة صلاحية المشاركة إلى بيانات القطيع العامة.

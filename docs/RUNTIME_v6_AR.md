# تشغيل النسخة المستقلة وترحيلها

يشغّل الأمر المحلي ست عمليات. تبقى عمليات المصدر منفصلة حتى عند تشغيلها على حاسوب واحد، وتُشتق صلاحيات كل طلب من Access. عند تعطّل Economics يستطيع Supply حفظ الوقائع وإيصالاتها داخل قاعدة Supply، وتبقى أحداث التسليم معلقة حتى وصول إقرار موقّع صالح.

| اسم الخدمة | اسم العملية وملف قاعدة SQLite | المنفذ المحلي | البيانات التي تملكها |
|---|---|---:|---|
| Web | web، دون قاعدة بيانات | 8000 | جلسة المتصفح والحد العام للطلبات |
| Access | access.sqlite3 | 8001 | الهوية والجلسات والعضويات والربط الصريح بهوية OIDC |
| livestock-core | herd.sqlite3 | 8002 | سجل القطيع والوقائع والمرفقات الخاصة |
| supply-service | operations.sqlite3 | 8003 | المخزون والصرف والتقييم وإيصالات الطلبات |
| economics-service | economics.sqlite3 | 8004 | الإسقاط الاقتصادي والوثائق والمراجع المالية |
| tracking-service | tracking.sqlite3 | 8005 | الأجهزة وإسنادها والقياسات والمراجعات |
| sahool-adapter | adapter.sqlite3 | 8006 | خرائط الربط ونسخ السياق المأذونة، في وضع التكامل فقط |

## الإقلاع المحلي

من جذر المصدر، تنشئ الأوامر التالية بيئة Python 3.12 خاصة. عرّف المسارات وأسماء المزرعة والمستخدم بنفسك، وأدخل كلمة المرور في ملف خاص خارج المصدر. يقبل CLI كلمة مرور من 12 إلى 128 محرفًا. استخدم مسارًا مستقلًا للحالة وللسجلات.

```bash
python -m venv "$VENV"
"$VENV/bin/python" -m pip install -r requirements.lock -r deployment/requirements-v6.lock
"$VENV/bin/python" -m cli bootstrap --db "$STATE/access.sqlite3" \
    --username "$OWNER" --password-file "$OWNER_PASSWORD_FILE" --tenant-name "$TENANT_NAME" --farm-name "$FARM_NAME"
"$VENV/bin/python" -m cli serve --state-dir "$STATE" --log-dir "$LOGS"
```

ينشئ المشغّل ثلاثة مفاتيح عشوائية مستقلة تحت `$STATE/event-keys` ويعيد استخدامها عند إعادة التشغيل. `bootstrap` و`provision` يسجلان المستأجر والمزرعة اللذين تأكد منهما Access في `$STATE/relay-scopes/scopes.json`. يقرأ كل ناشر هذا السجل الخاص ويحصل فقط على ملف مفتاحه، بينما يحصل Economics على ملفات مفاتيح المنتجين. يدعم المشغّل مسارًا خارجيًا صريحًا عبر `LIVESTOCK_OUTBOX_SCOPES_FILE`، ويظل تحديث ذلك الملف تحت إدارة صاحبه. لتسجيل نطاق مزرعة موجودة بعد ترحيلها استخدم:

```bash
"$VENV/bin/python" -m cli relay-scope --db "$STATE/access.sqlite3" \
  --tenant-id "$TENANT_ID" --farm-id "$FARM_ID" --outbox-scopes-file "$STATE/relay-scopes/scopes.json"
```

لكل ناشر متغير مستقل لملف مفتاحه، وهي `LIVESTOCK_CORE_EVENT_KEY_FILE` و`LIVESTOCK_SUPPLY_EVENT_KEY_FILE` و`LIVESTOCK_TRACKING_EVENT_KEY_FILE`. اعتمد ملفًا عاديًا خاصًا بصلاحية 0600. يؤكد سجل العملية بصمة المصدر ومنافذ الحلقة المحلية وحالة الاستعداد ومعرّفات الأبناء. يعيد خروج خدمة أعمال أثناء التشغيل نتيجة فشل وتُغلق العمليات التي أنشأها هذا المشغّل. ينفذ Ctrl-C إيقافًا منظمًا ويحفظ الحالة. تضيف `--profile integrated` عملية المحوّل. تتطلب قراءة سياق حقيقي إعداد `SAHOOL_URL` و`SAHOOL_MAP_FILE` و`SAHOOL_TOKEN_FILE` وفق عقد المحوّل.

يمكن ضبط هوية OIDC في بيئة Access عبر `OIDC_ISSUER` و`OIDC_CLIENT_ID` و`OIDC_REDIRECT_URI` و`OIDC_CLIENT_SECRET_FILE` عند الحاجة. اربط الهوية بحساب موجود عبر `cli oidc-link --db ... --issuer ... --subject ... --user-id ...`. مسار الرجوع في Web هو `/api/oidc/callback`، وبوابة Web تعطل سجل عناوين طلبات Uvicorn لتجنب حفظ معامل الرمز. يلزم للهوية المنشورة اختبار المزود الفعلي وإعداد HTTPS الصحيح.

## PostgreSQL

يتصل كل مالك بقاعدة مستقلة ويستخدم دور تشغيل مستقلًا محدودًا. توجد حزم SQL الصريحة في `deployment/postgres/`. ينشئ مسؤول العنقود قاعدة جديدة لكل مالك ودورَي تسجيل دخول منفصلين، مالكًا لقاعدة واحدة ودور تطبيق غير مالك دون SUPERUSER أو BYPASSRLS أو CREATEDB أو CREATEROLE أو REPLICATION أو عضوية في دور أعلى. نفّذ الترحيل قبل الإقلاع باستخدام ملف DSN خاص بصيغة `postgresql://...`. لا تضع URI في سجل الأوامر. لكل قاعدة من access وherd وoperations وeconomics وtracking وadapter نفّذ:

```bash
"$VENV/bin/python" -m tools.pg_migrate --service "$SERVICE_NAME" \
    --owner-dsn-file "$OWNER_DSN_FILE" --app-role "$APP_DB_ROLE"
```

يسحب الترحيل امتيازات PUBLIC على قاعدة الخدمة ومخططها، ويمنح دور التشغيل الاتصال والاستخدام والامتيازات اللازمة. يحفظ داخل المعاملة بصمات المخطط قبل وبعد التنفيذ وبصمة ملف SQL ونسخته ومالك الخدمة. عند إعادة الأمر يفحص الكتالوج ويعيد إيصال already_applied إذا تطابق. يقارن فحص الاستعداد الأعمدة والقيود والفهارس والمشغلات والدوال وسياسات الصفوف والمالك والمنح. تستخدم Access قائمة صلاحيات صريحة لقراءة هوية ما قبل الدخول وتحديث الجلسات والمحاولات. تعديل الحسابات والعضويات والروابط يتم عبر مسار الإدارة.

يعمل `FORCE ROW LEVEL SECURITY` على جداول مجال الأعمال الفعلية بما فيها الوقائع والإيصالات. تمرر المستودعات `Database.connect(principal=...)` و`transaction(principal=...)`، ويُضبط سياق المستأجر والمزرعة داخل المعاملة ويُغلق الاتصال عند نهايتها. القراءة بلا سياق لا تعرض صفًّا، ويمنع فحص السياسة الإدخال خارج النطاق. تسلسل الكتابات داخل المزرعة يحمي حساب تسلسل الصندوق وسباقات المخزون. دور قاعدة الخدمة نفسه موثوق في نقل سياق الهوية المصادق عليه؛ محفاظة سر اعتماد ذلك الدور مطلوبة. توفر الخدمة عبارات استعلام ذات معاملات مربوطة، وتنفذ نسخة PostgreSQL ثلاث صيغ إدخال صريحة خاصة بهوية Access. لا ينفذ تشغيل التطبيق مخطط SQLite على PostgreSQL.

لإدارة Access استخدم `--owner-dsn-file` مكان `--db`. عيّن `--outbox-scopes-file "$STATE/relay-scopes/scopes.json"` عند bootstrap أو provision عبر PostgreSQL ليقرأ الناشر النطاق الموافق لهذا النشر. في مجلد ملفات التشغيل الخاص ضع `access.dsn` و`herd.dsn` و`operations.dsn` و`economics.dsn` و`tracking.dsn`، وأضف `adapter.dsn` عند اختيار التكامل. تُقبل ملفات خاصة عادية. لتشغيل المنظومة:

```bash
"$VENV/bin/python" -m cli serve --state-dir "$STATE" --log-dir "$LOGS" --dsn-dir "$APP_DSN_DIR"
```

يقبل التشغيل المباشر `python -m runtime` اسم الخدمة في SERVICE وملف الاتصال عبر DATA_DSN_FILE أو ملف SQLite عبر DATA_DB. تعتمد الخدمات على ACCESS_URL، ويستخدم Supply وTracking كذلك HERD_URL. توفر Web إعدادات OPERATIONS_URL وHERD_URL وTRACKING_URL وLIVESTOCK_ECONOMICS_URL وPUBLIC_ORIGIN. يسمح HTTP للواجهة المحلية عند ضبط ALLOW_INSECURE_LOCAL=true مع أصل حلقة محلية.

## ترحيل v5 والرجوع

أوقف الكتّاب وحدد قاعدة الخدمة الأصلية. تُجرى كل تجربة على نسخة SQLite احتياطية متسقة في مجلد جديد، مع بصمة مخطط المصدر والهدف وبصمة ملف الناتج في migration.json. يُرفض استبدال هدف موجود أو قبول مخطط مجهول. يتأكد Core من العلاقات ويحافظ على الحيوان وهويته، ويعيد Supply بناء روابط الوقائع من سجل التدقيق والإيصالات الأصلية.

```bash
"$VENV/bin/python" -m cli migrate-sqlite --service herd --source "$V5/herd.sqlite3" --destination "$NEW_CORE"
"$VENV/bin/python" -m cli migrate-sqlite --service operations --source "$V5/operations.sqlite3" --destination "$NEW_SUPPLY"
"$VENV/bin/python" -m cli migrate-sqlite --service access --source "$V5/access.sqlite3" --destination "$NEW_ACCESS"
```

أظهر شاهد محلي على قواعد ولّدتها فعليًا شيفرة v5 احتفاظ النسخ الثلاث بالاستعداد، واسترجاع الحيوان ودفعة العلف بقيم الإيصالات القديمة، ونقل واقعة واحدة فعلية من سجل العلف. بعد المطابقة يُختار مالك كتابة واحد. قبل حصول كتابات جديدة يمكن استخدام النسخة الأصلية، وبعدها يجب مصالحة تغييرات النسخة الجديدة وإيصالاتها قبل تحويل مسار الكتابة.

يفحص `deployment/migrations/frappe_reconcile.py` تصدير JSON صريحًا ومخططات DocType من شجرة Navari أو Rancher المقابلة. يتطلب الغلاف version=1 وsource_system وsource_instance وsource_checkpoint وtenant_id وfarm_id وrows. تتضمن كل مادة doctype وname ومحتوى الصف. يخرج تقرير قراءة فقط يتضمن عدد الصفوف وبصماتها وبصمات مخططاتها ومالكها المرشح ومشكلات المراجع والتواريخ والوسوم والوحدات. عينتا المصدر الأصلي أفصحتا عن 22 و30 مخطط DocType على التوالي. استخدمت التجربة صفوفًا تركيبية، ولم تتوفر بيانات مزرعة فعلية أو نافذة قطع أو موافقة على نقل سلطة الدفتر.

```bash
"$VENV/bin/python" -m deployment.migrations.frappe_reconcile \
   --product rancher --source-tree "$READ_ONLY_SOURCE" --export "$SCOPED_EXPORT" \
   --tenant "$TENANT_ID" --farm "$FARM_ID" --report "$NEW_PRIVATE_REPORT"
```

## النسخ والاستعادة

يستخدم النسخ المحلي SQLite Backup API. تحفظ ملفات SQLite وقاعدة Access الخاصة ومرفقات القطيع على وسيط خاص. تحفظ ملفات كلمات المرور ومفاتيح الأحداث وملفات DSN منفصلة عن النسخة؛ تحتوي نسخة Access بيانات مصادقة حساسة ضمن قاعدة الهوية نفسها. أوقف مشغّل الحالة وكل كاتب مستقل قبل النسخ متعدد الخدمات. يتعارض قفل المشغّل المحلي تلقائيًا مع النسخ. يُنشأ هدف الاستعادة في مسار جديد وتُفحص كل بصمة SHA-256.

```bash
"$VENV/bin/python" -m tools.backup_restore backup "$STATE" "$PRIVATE_SNAPSHOT"
"$VENV/bin/python" -m tools.backup_restore restore "$PRIVATE_SNAPSHOT" "$NEW_STATE"
```

يستخدم PostgreSQL لقطة معاملات مشتركة مع pg_dump، وتُنسخ مرفقات Core من المعرّفات المشار إليها في اللقطة مع مطابقة الحجم والبصمة. يجب أن يملك حساب النسخ صلاحية قراءة كل الصفوف رغم FORCE RLS؛ يفشل النسخ محدود الرؤية. تُستعاد قاعدة كل خدمة إلى قاعدة منفصلة فارغة ذات مالك وأدوار متوافقة، مع منع امتيازي PUBLIC CREATE وTEMP والاتصال العام قبل نشر الوجهة. تتطلب أدوات الاستعادة `pg_restore` و`psql` من مجلد أدوات PostgreSQL المحدد. في v10 تشمل معاملة SQL الواحدة حارس الوجهة الفارغة والاستعادة ومطابقة مرفقات Core بالبيانات الملتزمة؛ يؤدي الخطأ إلى التراجع وإزالة مجلد المرفقات الجديد. عيّن ATTACHMENT_DIR إلى المسار الجديد عند تشغيل Core المستعاد. هذه أداة لاستعادة نسخ موثوقة ومغلقة أمام الكتّاب أثناء الإجراء؛ ليست منفذًا آمنًا لتشغيل أرشيف SQL وارد من مصدر غير موثوق، ولا تجمع تلقائيًا آثار ما بعد نقطة النسخ.

```bash
"$VENV/bin/python" -m tools.backup_restore pg-backup --dsn-file "$BACKUP_DSN" --bin-dir "$PG_BIN" \
   --attachments "$CORE_MEDIA" "$PRIVATE_PG_SNAPSHOT"
"$VENV/bin/python" -m tools.backup_restore pg-restore --dsn-file "$EMPTY_TARGET_ADMIN_DSN" --bin-dir "$PG_BIN" \
   --attachments "$NEW_CORE_MEDIA" "$PRIVATE_PG_SNAPSHOT"
```

## المختبر

توفر `deployment/README.md` أوامر Compose للملفات التعريفية standalone وintegrated وtracking وlab، واختيار SQLite أو PostgreSQL. تم التحقق من إعدادات Compose بأداة أصلية. يتطلب بناء حاويات وتشغيلها محركًا محليًا متاحًا.

```bash
"$VENV/bin/python" -m pip install -r deployment/requirements-browser.lock
export LIVESTOCK_PG_BIN="$PG_BIN"
export CHROMIUM_BIN="$CHROMIUM_EXECUTABLE"
"$VENV/bin/python" -m tools.local_lab_v6 --browser
```

يستخدم المختبر عنقود PostgreSQL مؤقتًا جديدًا وتسجيل SCRAM واتصالات TCP محلية، ويوقف عمليته الخاصة عند الانتهاء. تفصل الأدلة إعدادات Compose عن تشغيله، وتفصل اختبارات Chromium وIndexedDB عن تأهيل أجهزة ميدانية أو قبول مزود هوية حقيقي.

إذا اكتمل حفظ الحساب وتوقف تحديث سجل نطاقات العامل، يبقى الحساب في Access وتبقى أحداث المزرعة معلقة. استخدم `relay-scope` بعد إصلاح الملف لربط النطاق الموجود، ثم تحقق من إقرار الإرسال في واجهة outbox. يُقبل حتى 512 نطاقًا ضمن حد الملف 64 KiB المطابق لحد عامل التسليم.

# تشغيل الإصدار المحلي v5

يشغّل هذا المسار أربع خدمات مستقلة: الصلاحيات، والقطيع، والعمليات، وواجهة
الويب. لكل خدمة بيانات ملف SQLite منفصل، ولا تملك واجهة الويب قاعدة بيانات.
نقطة التشغيل الموحدة هي `python -m runtime`، وأداة الإدارة والتشغيل المحلي هي
`python -m cli`.

تم التحقق من تشغيل الخدمات الأربع فعليًا عبر TCP على loopback بحساب UID 1000،
ومن جاهزيتها وانتهاء عملياتها وتحرير منافذها بعد الاختبار المحدود. لا يشكّل
هذا الاختبار قبولًا لمسار تسجيل الدخول والمتصفح الكامل؛ لذلك المسار أدلته
المستقلة. ملفات Docker خضعت لفحص بنيوي، ولم تُبنَ الصور أو تُشغّل الحاويات.

## 1. البيئة والاعتماديات

المسار المتحقق منه هو Linux مع CPython 3.12. يسجّل `requirements.in` أربع
اعتماديات مباشرة، ويسجّل `requirements.lock` الإصدارات المثبّتة للإغلاق الفعلي
المكوّن من 16 حزمة. تم تقييم شروط metadata الخاصة بالمنصة والإضافات، ولم تُفعّل
إضافات `standard` أو `full` غير المطلوبة.

هذه قائمة إصدارات؛ لم تُنزّل حزم التثبيت ولم تُتحقق بصمات ملفاتها أو إتاحتها
في سجل خارجي. عند تجهيز بيئة جديدة، تكون عملية تثبيت هذه القائمة والتحقق منها
خطوة مستقلة. مثال لبيئة يجهزها المشغّل من مصدر حزم موثوق:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.lock
```

لم تُنفّذ أوامر التثبيت هذه عند إعداد الحزمة. نفّذ بقية الأوامر من جذر المشروع
الذي يحتوي `runtime.py` و`cli.py`. استيراد هذين الملفين لا ينشئ قاعدة بيانات؛
تُهيّأ قاعدة الخدمة عندما تُستدعى دالة تطبيقها عند بدء التشغيل.

## 2. مجلد الحالة وملف كلمة المرور

اختر مجلدًا دائمًا خارج مجلد المصدر وسياق بناء الصورة. المثال التالي يضع
الحالة في مجلد مجاور للمشروع، وتحتوي متغيراته مسارات فقط:

```bash
export LIVESTOCK_STATE_DIR="$PWD/../livestock-v5-state"
export LIVESTOCK_SECRET_FILE="$LIVESTOCK_STATE_DIR/owner-password"
```

يمكن إنشاء ملف كلمة المرور بإدخال مخفي، دون وضع قيمتها في وسيطات الأمر أو
متغيرات البيئة أو سجل الصدفة:

```bash
python - <<'PY'
import getpass
import os
from pathlib import Path

state = Path(os.environ['LIVESTOCK_STATE_DIR'])
state.mkdir(parents=True, exist_ok=True, mode=0o700)
password = getpass.getpass('كلمة مرور المالك: ')
confirmation = getpass.getpass('أعد إدخال كلمة المرور: ')
if password != confirmation or not 12 <= len(password) <= 128:
    raise SystemExit('الكلمتان غير متطابقتين أو الطول خارج 12 إلى 128 حرفًا.')
descriptor = os.open(os.environ['LIVESTOCK_SECRET_FILE'],
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
    stream.write(password + '\n')
PY
```

يرفض المثال استبدال ملف موجود. يقبل CLI ملفًا عاديًا بنص UTF-8 يحتوي كلمة
مرور واحدة بطول 12 إلى 128 حرفًا، مع نهاية سطر واحدة اختيارية. تُحفظ المسافات
داخل كلمة المرور وعند طرفيها، ولا توجد كلمة مرور افتراضية. احتفظ بالملف خارج
المصدر والصور وتقارير التحقق.

## 3. إنشاء المالك الأول

اختر اسم المستخدم والأسماء المعروضة بنفسك. النصوص بين علامات الاقتباس هنا
مواضع للاستبدال، وليست حسابات مجهزة مسبقًا:

```bash
python -m cli bootstrap \
  --db "$LIVESTOCK_STATE_DIR/access.sqlite3" \
  --username 'اسم-المالك-الذي-تختاره' \
  --password-file "$LIVESTOCK_SECRET_FILE" \
  --display-name 'اسم المالك المعروض' \
  --tenant-name 'اسم المنشأة' \
  --farm-name 'اسم المزرعة'
```

تُطبع ثلاثة معرّفات فقط بصيغة JSON: `actor_id` و`tenant_id` و`farm_id`. لا تُطبع
كلمة المرور أو تجزئتها. احتفظ بمعرّفي المنشأة والمزرعة لإضافة حسابات أخرى.

يرفض `bootstrap` مخزنًا يحتوي أي مستخدم، حتى لو تغير اسم المستخدم في الأمر.
لا يعيد تعيين كلمة مرور موجودة ولا ينشئ منشأة ثانية بصمت. يجري CLI قفلًا محليًا
لتسلسل أوامر الإدارة، ثم يستخدم وظيفة التزويد الفعلية لخدمة الصلاحيات.

لإضافة حساب إلى مزرعة موجودة، أنشئ ملف كلمة مرور مستقلًا للحساب، ثم نفّذ:

```bash
python -m cli provision \
  --db "$LIVESTOCK_STATE_DIR/access.sqlite3" \
  --username 'اسم-المستخدم-الجديد' \
  --password-file '/مسار/خاص/خارج/المشروع/كلمة-مرور-الحساب' \
  --display-name 'اسم المستخدم المعروض' \
  --tenant-id 'معرف-المنشأة-من-نتيجة-التهيئة' \
  --farm-id 'معرف-المزرعة-من-نتيجة-التهيئة' \
  --role viewer
```

الأدوار المسموحة: `owner` و`manager` و`operator` و`viewer`. يجب أن تكون المنشأة
والمزرعة موجودتين ومتطابقتين؛ لا ينشئ `provision` نطاقًا جديدًا بسبب معرّف خاطئ.
هذه أوامر إدارة محلية، ولا توجد واجهة HTTP لتجاوز تسجيل الدخول.

## 4. تشغيل الخدمات الأربع محليًا

```bash
python -m cli serve \
  --state-dir "$LIVESTOCK_STATE_DIR" \
  --log-dir "$LIVESTOCK_STATE_DIR/logs"
```

عند وصول الخدمات الأربع إلى `/health/ready`، يطبع الأمر حدث `ready` مع عناوينها
ومعرّفات عملياتها ومجلد سجل هذه الجولة. افتح العنوان الدقيق:

`http://127.0.0.1:8000`

| الخدمة | العنوان الافتراضي | ملف البيانات |
| --- | --- | --- |
| الويب | `http://127.0.0.1:8000` | لا يوجد |
| الصلاحيات | `http://127.0.0.1:8001` | `access.sqlite3` |
| القطيع | `http://127.0.0.1:8002` | `herd.sqlite3` |
| العمليات | `http://127.0.0.1:8003` | `operations.sqlite3` |

يثبّت المشغّل المحلي النقل على loopback، ويبدأ عملية واحدة لكل خدمة. يتجاهل
إعدادات Uvicorn الموروثة التي قد تغيّر النقل أو تفعّل إعادة التحميل، ويضبط
الإعدادات المحلية صراحةً. استخدام هذا المشغّل هو اختيار صريح لوضع HTTP المحلي؛
تُضبط `ALLOW_INSECURE_LOCAL=true` مع عنوان loopback فقط.

اضغط `Ctrl+C` لإيقاف الجولة. يرسل المشغّل الإشارة إلى مجموعات العمليات التي
أنشأها فقط، وينتظر انتهاءها؛ لا يستخدم `pkill` ولا يوقف عمليات أخرى. تبقى ملفات
البيانات محفوظة. لكل جولة مجلد سجلات مستقل، وملف `process-state.json` يتغير من
`starting` إلى `ready` ثم `stopped`.

لتشغيل محدود المدة بعد الجاهزية:

```bash
python -m cli serve \
  --state-dir "$LIVESTOCK_STATE_DIR" \
  --log-dir "$LIVESTOCK_STATE_DIR/logs" \
  --ready-timeout 30 \
  --duration 60
```

يمكن تغيير المنافذ بواسطة `--web-port` و`--access-port` و`--herd-port`
و`--operations-port`. يجب أن تكون مختلفة ومتاحة؛ يفشل البدء إذا كان منفذ مستخدمًا
دون تغيير العملية التي تستخدمه. لا ينشئ `serve` حسابًا تلقائيًا. جاهزية مخطط
قاعدة الصلاحيات لا تعني وجود مالك قبل تنفيذ `bootstrap`.

## 5. تشغيل كل خدمة في عملية يديرها المشغّل بنفسه

يمكن تشغيل الأوامر التالية في أربع جلسات منفصلة. اختر أسماء ملفات مختلفة لكل
خدمة بيانات كما في المثال:

```bash
SERVICE=access DATA_DB="$LIVESTOCK_STATE_DIR/access.sqlite3" \
PORT=8001 UVICORN_HOST=127.0.0.1 python -m runtime
```

```bash
SERVICE=herd DATA_DB="$LIVESTOCK_STATE_DIR/herd.sqlite3" \
ACCESS_URL=http://127.0.0.1:8001 \
PORT=8002 UVICORN_HOST=127.0.0.1 python -m runtime
```

```bash
SERVICE=operations DATA_DB="$LIVESTOCK_STATE_DIR/operations.sqlite3" \
ACCESS_URL=http://127.0.0.1:8001 HERD_URL=http://127.0.0.1:8002 \
PORT=8003 UVICORN_HOST=127.0.0.1 python -m runtime
```

```bash
SERVICE=web ACCESS_URL=http://127.0.0.1:8001 \
HERD_URL=http://127.0.0.1:8002 OPERATIONS_URL=http://127.0.0.1:8003 \
PUBLIC_ORIGIN=http://127.0.0.1:8000 ALLOW_INSECURE_LOCAL=true \
PORT=8000 UVICORN_HOST=127.0.0.1 python -m runtime
```

| المتغير | العقد |
| --- | --- |
| `SERVICE` | إلزامي: `access` أو `herd` أو `operations` أو `web` |
| `DATA_DB` | مسار ملف دائم لكل خدمة بيانات؛ يرفض `:memory:` |
| `ACCESS_URL` | إلزامي للقطيع والعمليات والويب |
| `HERD_URL` | إلزامي للعمليات والويب |
| `OPERATIONS_URL` | إلزامي للويب |
| `PUBLIC_ORIGIN` | أصل الواجهة الدقيق؛ دون مسار أو بيانات دخول |
| `ALLOW_INSECURE_LOCAL` | `false` افتراضيًا؛ السماح بـHTTP يتطلب `true` وعنوان loopback |
| `PORT` | من 1 إلى 65535؛ يتقدّم على `UVICORN_PORT` |
| `UVICORN_HOST` | `127.0.0.1` افتراضيًا؛ تضبطه صورة Docker إلى `0.0.0.0` داخل الحاوية |

يفوّض `runtime` خيارات الخادم الأخرى إلى CLI الخاص بـUvicorn؛ بذلك تبقى
إعداداته القياسية مثل `UVICORN_LOG_LEVEL` و`UVICORN_ACCESS_LOG` ذات معناها
المعتاد. لم يُثبت اختبار الجاهزية قدرة تشغيل متعددة العمال أو سعة تحميل
معينة. لا تُقبل بيانات دخول مضمنة في عناوين الخدمات.

## 6. Docker Compose: ملفات مجهزة، والبناء غير منفذ

المسار الموصى به هو `deployment/Dockerfile` و`deployment/compose.yaml`؛ تبني
الصورة المشتركة أربع صور بأسماء خدمات منفصلة. راجع `deployment/README.md`
لتفاصيل الملكية والـvolumes وخطوة تثبيت digest الصورة الأساسية.

في مضيف يتوفر عليه Docker وبعد التحقق من الصورة الأساسية، تكون الأوامر:

```bash
docker compose -f deployment/compose.yaml build
```

تستخدم التهيئة الأولى overlay وprofile صريحين. المتغيرات التالية تحتوي أسماء
ومسار ملف فقط، ولا تحتوي قيمة كلمة المرور:

```bash
export BOOTSTRAP_USERNAME='اسم-المالك-الذي-تختاره'
export BOOTSTRAP_TENANT_NAME='اسم المنشأة'
export BOOTSTRAP_FARM_NAME='اسم المزرعة'
export BOOTSTRAP_PASSWORD_FILE="$LIVESTOCK_SECRET_FILE"
docker compose -f deployment/compose.yaml -f deployment/compose.bootstrap.yaml \
  --profile bootstrap run --rm bootstrap
```

يجب أن يكون ملف السر خارج سياق البناء وقابلًا للقراءة بواسطة UID 1000. لا
تُركّب كلمة المرور في الخدمات الدائمة، ولا تُنسخ إلى الصورة. تستخدم التهيئة
volume الصلاحيات نفسه، ولا تحتاج شبكة.

```bash
export PUBLIC_ORIGIN='http://127.0.0.1:8000'
export ALLOW_INSECURE_LOCAL=true
docker compose -f deployment/compose.yaml up -d
docker compose -f deployment/compose.yaml ps
```

ينشر Compose منفذ الويب فقط على `127.0.0.1`. الخدمات الداخلية لا تنشر منافذ
على المضيف. تعمل جميع الخدمات بحساب 1000:1000، وجذر ملفات للقراءة فقط و`tmpfs`
مؤقت، مع volume منفصل لكل خدمة بيانات. فحوص الصحة تتصل بـ`/health/ready`
الفعلية؛ ويرسل فحص الويب ترويسة Host المطابقة للأصل المضبوط.

إيقاف الحاويات مع الإبقاء على البيانات:

```bash
docker compose -f deployment/compose.yaml down
```

الخيار `--volumes` يحذف بيانات volumes؛ ليس جزءًا من أمر الإيقاف المعتاد.
لا يغطي هذا الإصدار قبول النسخ الاحتياطي والاستعادة أو ترحيل الملكية لـvolume
قديم. التحقق من TLS والنشر البعيد وdigest السجل بوابات مستقلة لم تُنفّذ هنا.

## 7. ما تثبته أدلة هذه المرحلة

| الدليل | النتيجة والحد |
| --- | --- |
| اختبارات عقد التشغيل والـCLI | 17 طريقة unittest ناجحة؛ تشمل استيرادًا بلا إنشاء بيانات، التهيئة الفعلية، رفض إعادة التهيئة، نطاق الحساب الإضافي وإيقاف العمليات المملوكة |
| اعتماديات البيئة المثبّتة | 16 حزمة؛ فُحصت 83 حافة metadata، منها 23 شرطًا فعالًا؛ التنزيل وبصمات ملفات الحزم لم يُنفّذا |
| التشغيل المحلي المحدود | محاولة واحدة ناجحة؛ أربع عمليات Uvicorn فعلية، TCP loopback، ثلاثة ملفات SQLite، وفحص تحرير العمليات والمنافذ بعد الإيقاف |
| Docker | 21 فحصًا بنيويًا؛ البناء وتشغيل الحاويات والتحقق من digest: `NOT_RUN` لغياب Docker |

أوامر إعادة فحص عقد التشغيل:

```bash
python -m unittest -v tests.test_runtime_contract
```

توجد سجلات المرحلة في أدلة `runtime`، بما فيها `NATIVE_READINESS.json` و
`dependency-closure.json` وسجل اختبارات التشغيل. لا تحتوي هذه الأدلة قواعد
بيانات أو كلمات مرور اختبار أو رموز جلسات. توجد قيود إضافية معلنة على مستوى
المنتج، منها OIDC وPostgreSQL/RLS وموصل Sahool؛ لا يضيف مسار التشغيل هذه القدرات.

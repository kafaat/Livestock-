# فحص النسخة المستقلة في GitHub Actions

يشغّل ملف `.github/workflows/ci.yml` مهمتين على جهازين مؤقتين من نوع `ubuntu-24.04` لكل عملية دفع أو طلب دمج أو تشغيل يدوي. لكل مهمة صلاحية قراءة محتوى المستودع. يتحقق الفحص من مطابقة `HEAD` لقيمة `GITHUB_SHA`، ويحفظ بصمة شجرة Git بجوار نتائج الاختبارات. في طلبات الدمج تشير البصمة إلى الشجرة التي اختبرها GitHub.

## اختبار Python وNode والعميل

تستخدم المهمة Python 3.12 وNode 24. تثبّت الحزم الثنائية من `requirements.lock` و`deployment/requirements-v6.lock` و`deployment/requirements-browser.lock` في بيئة افتراضية مؤقتة، وتشغّل `pip check`. تثبّت Playwright متصفح Chromium الحقيقي ومكتبات النظام اللازمة. يختبر التشغيل أن مسار المتصفح قابل للتنفيذ، وأن أدوات PostgreSQL 16 الأصلية متاحة. ينشئ اختبار PostgreSQL عنقوده المؤقت وأدوارًا مقيّدة في حساب المشغّل العادي.

تستخدم المراحل الأدوات نفسها المعلنة في `lab.json`. تجمع مرحلة Python كامل كتالوج unittest وتطابق معرّفاته مع نتائج التنفيذ. يشغّل محوّل Node الاختبارات حقيقةً ويحفظ JUnit الأصلي والمطبّع. يشغّل اختبار العميل ست خدمات مستقلة على منافذ محلية ويدقّق العمليات والجاهزية والملفات المستعادة بعد إعادة التشغيل. تُحفظ السجلات حتى عند إخفاق مرحلة سابقة إذا كانت أدوات التنفيذ قد جُهّزت.

للتكرار محليًا، جهّز البيئة من ملفات التثبيت الثلاثة، وفعّلها، وحدّد مجلد أدوات PostgreSQL 16 وملف Chromium التنفيذي. ينبغي أن يكون `CI_EVIDENCE` مجلدًا جديدًا خارج المستودع.

```bash
export PYTHONDONTWRITEBYTECODE=1
export LIVESTOCK_PG_BIN=/usr/lib/postgresql/16/bin
export CHROMIUM_BIN="$(python -c 'from playwright.sync_api import sync_playwright; p=sync_playwright().start(); print(p.chromium.executable_path); p.stop()')"
CI_EVIDENCE="$(mktemp -d)"
python -B tools/run_unittest.py --junit "$CI_EVIDENCE/python.xml"
PORTABLE_CI_LAB_JUNIT_XML="$CI_EVIDENCE/frontend.xml" python -B tools/run_node_tests.py
python -B tools/native_acceptance.py --output "$CI_EVIDENCE/native" --budget-seconds 110
```

تحفظ المهمة `source.txt` و`toolchain.txt` وملفات JUnit والكتالوج وأحداث التنفيذ وسجل كل أمر وملف `SHA256SUMS`. مهلة المهمة 30 دقيقة، وميزانية رحلة العميل 110 ثوانٍ. مهلة مرحلة Python في GitHub اثنتا عشرة دقيقة لاستيعاب تفاوت سرعة المشغّل. تُرفق الأدلة لمدة سبعة أيام.

## اختبار Docker Compose

تبني المهمة الصور من ملف Docker المثبّت ببصمة الصورة الأساسية، ثم تستعمل طبقة bootstrap لإنشاء حساب ومزرعة اصطناعيين في مجلدات وموارد تحمل رقم التشغيل ومحاولته. تحفظ المفاتيح وكلمة المرور في مجلد خاص خارج سياق البناء. تُنتظر صحة الخدمات الست عبر `compose up --wait`، ويُتاح منفذ Web على العنوان المحلي وحده.

يتصل `tests/ci_http_smoke.py` بالواجهة العامة، ويتحقق من الجاهزية وتسجيل الدخول وجلسة CSRF، ثم يسجل حيوانًا ويعيد الطلب بالمفتاح نفسه. يتحقق من تطابق الإيصالين ووجود صف واحد، ويسجل الخروج. يحذف المشغّل حاوياته وأحجامه المؤقتة عند الانتهاء. يُرفع سجل البناء والاختبار وحالة الخدمات وبصمة المصدر. مهلة المهمة 25 دقيقة.

## مصدر أدوات GitHub وحدود الشاهد المحلي

ثُبتت الإجراءات بمعرّفات commit الكاملة المطابقة للوسوم الرسمية. لا تُحفظ بيانات اعتماد checkout في المستودع المحلي.

| الإجراء | الإصدار | commit |
|---|---|---|
| checkout | [v6.0.2](https://github.com/actions/checkout/releases/tag/v6.0.2) | `de0fac2e4500dabe0009e67214ff5f5447ce83dd` |
| setup-python | [v6.2.0](https://github.com/actions/setup-python/releases/tag/v6.2.0) | `a309ff8b426b58ec0e2a45f0f869d46889d02405` |
| setup-node | [v6.2.0](https://github.com/actions/setup-node/releases/tag/v6.2.0) | `6044e13b5dc448c55e2357c09f80417699197238` |
| upload-artifact | [v7.0.2](https://github.com/actions/upload-artifact/releases/tag/v7.0.2) | `cf430e030ddbb5b0abf93d22962f4752f3646cd9` |

فُحصت صياغة سير العمل محليًا باستخدام actionlint، وفُحص برنامج shell باستخدام bash. أمكن جلب عجلات Linux للإصدارات الـ27 المثبتة، واجتاز عميل Compose الحسابي رحلة HTTP على ست خدمات محلية حقيقية. يعتمد التشغيل المستضاف على وصول المشغّل إلى فهرس Python ومستودعات النظام ومصدر Chromium وسجل الصور. تُثبت نتيجة بناء الحاويات وتنفيذ GitHub Actions من مرفقات تشغيل مستضاف فعلي. بيئة التحقق المحلية لا تتضمن محرك Docker، ولم يُطلب إطلاق تشغيل عن بعد.

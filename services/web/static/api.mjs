/** Same-origin BFF client. No bearer credentials are exposed to this module. */
export class ApiError extends Error {
  constructor(status, code, message, details = {}) {
    super(message || "Request failed");
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export class UncertainResultError extends Error {
  constructor(cause) {
    super("The mutation outcome could not be confirmed.");
    this.name = "UncertainResultError";
    this.cause = cause;
  }
}

export class ApiClient {
  constructor(fetcher = globalThis.fetch.bind(globalThis)) {
    this.fetcher = fetcher;
  }

  async logout(csrf) {
    return this.request("/api/logout", { method: "POST", body: "{}", csrf });
  }

  async request(path, { method = "GET", body, csrf, key, signal, mutation = false,receiptKind='entity',expectedActor,expectedTenant,expectedFarm } = {}) {
    if (!/^\/api\/(?!\/)/.test(path) || /[\r\n\\]/.test(path)) {
      throw new TypeError("Only relative BFF endpoints are allowed.");
    }
    if (mutation && (method !== "POST" || !csrf || !key || typeof body !== "string")) {
      throw new TypeError("A mutation requires a frozen body, CSRF token and key.");
    }
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (csrf) headers["X-CSRF-Token"] = csrf;
    if (key) headers["Idempotency-Key"] = key;
    if(expectedActor)headers['X-Operation-Actor']=expectedActor;
    if(expectedTenant)headers['X-Operation-Tenant']=expectedTenant;
    let response;
    try {
      response = await this.fetcher(path, {
        method, headers, body, signal,
        credentials: "same-origin", mode: "same-origin", redirect: "error", cache: "no-store",
      });
    } catch (error) {
      if (mutation) throw new UncertainResultError(error);
      throw error;
    }
    if (response.status === 204) {
      if (mutation) throw new UncertainResultError(new Error("Missing mutation receipt."));
      return null;
    }
    let result;
    try {
      result = await response.json();
    } catch (error) {
      if (mutation) throw new UncertainResultError(error);
      throw new ApiError(response.status, "invalid_response", "The response could not be read.");
    }
    if (!response.ok) {
      const error = new ApiError(response.status, result?.error?.code || "request_failed",
        result?.error?.message, result?.error?.details || {});
      error.correlationId=result?.error?.correlation_id;
      // A gateway/service error can occur after a durable domain commit.
      if (mutation && response.status >= 500) throw new UncertainResultError(error);
      throw error;
    }
    if (mutation && !validReceipt(result,receiptKind,{farm:expectedFarm,tenant:expectedTenant,actor:expectedActor,body:body?JSON.parse(body):null})) {
      throw new UncertainResultError(new Error("Missing mutation receipt."));
    }
    return result;
  }
}

export function validReceipt(result,kind='entity',expected={}){
  if(!result||typeof result!=='object'||Array.isArray(result))return false;
  const scoped=item=>(!expected.farm||item?.farm_id===expected.farm)&&(!expected.actor||!item?.recorded_by||item.recorded_by===expected.actor);
  if(kind==='entity')return typeof result.id==='string'&&result.id.length>0&&scoped(result);
  if(kind==='batch'){
    if(!Array.isArray(result.items)||!result.items.length||!result.items.every(item=>typeof item?.id==='string'&&item.id.length>0&&scoped(item)))return false;
    const events=expected.body?.events;
    if(events&&(!Array.isArray(events)||events.length!==result.items.length))return false;
    if(events&&!events.every((event,i)=>!event.provider_event_id||(result.items[i].provider_event_id===event.provider_event_id&&result.items[i].device_id===event.device_id)))return false;
    return true;
  }
  if(kind==='delivery')return typeof result.envelope?.event_id==='string'&&typeof result.receipt==='string'&&typeof result.acknowledged_at==='string'
    &&(!expected.farm||result.envelope.farm_id===expected.farm)&&(!expected.tenant||result.envelope.tenant_id===expected.tenant)
    &&(!expected.body?.event_id||result.envelope.event_id===expected.body.event_id);
  return false;
}

export function friendlyError(error, { login = false } = {}) {
  if (error?.name === "InputError") return error.message;
  if(error?.name==='OfflineStorageError')return error.message;
  if(error?.name==='IntentConflictError')return 'العملية محفوظة أو يتابعها تبويب آخر. حدّث قائمة الطلبات وتابع المحاولة الأصلية.';
  if (error instanceof UncertainResultError) {
    return "لم يصل تأكيد الحفظ. قد يكون الطلب قد حُفظ بالفعل. احتفظنا ببياناته لتعيد المحاولة نفسها بأمان.";
  }
  if (!(error instanceof ApiError)) return "تعذر الاتصال بالخدمة. تحقّق من الاتصال ثم أعد المحاولة.";
  const code = String(error.code || "").toLowerCase();
  if(code==='operation_scope_changed')return 'تغيّر الحساب في تبويب آخر. سجّل الدخول بالحساب صاحب العملية قبل إعادة المحاولة.';
  if(code==='control_not_qualified')return 'هذا الجهاز غير مؤهّل للتحكم الفعلي. لم يُرسل أي أمر.';
  if (error.status === 401) return login ? "اسم المستخدم أو كلمة المرور غير صحيحة، أو أن الحساب غير متاح." : "انتهت الجلسة. سجّل الدخول مجددًا للمتابعة.";
  if (/csrf|origin/.test(code)) return "تعذر التحقق من طلبك. سجّل الخروج ثم ادخل مجددًا للمتابعة.";
  if (error.status === 403) return "ليست لديك صلاحية تنفيذ هذا الإجراء في المزرعة المحددة.";
  if (/insufficient|overdraft|stock/.test(code)) return "الكمية المطلوبة أكبر من الرصيد المتاح في دفعة العلف.";
  if (/duplicate_tag|tag_exists|tag_conflict/.test(code)) return "هذا الوسم مسجّل بالفعل في المزرعة. أدخل وسمًا مختلفًا.";
  if (/already_void|voided/.test(code)) return "تم إبطال هذا الصرف مسبقًا. حدّث السجلات لعرض حالته الحالية.";
  if (/version/.test(code)) return "تغيّر السجل منذ فتحه. حدّث السجلات ثم افتح الإجراء مجددًا.";
  if (/before_birth|predates_birth/.test(code)) return "هذا الوقت يسبق ميلاد الحيوان وفق بيانات عمره المسجّلة.";
  if (/before_receipt|predates_receipt/.test(code)) return "لا يمكن أن يسبق وقت الصرف وقت استلام دفعة العلف.";
  if (/future/.test(code)) return "التاريخ أو الوقت يقع في المستقبل. راجعه ثم أعد الحفظ.";
  if (/parent_born_after_child/.test(code)) return "لا يمكن أن يكون ميلاد أحد الأبوين لاحقًا لميلاد الحيوان. راجع تواريخ الميلاد.";
  if (/parent|dam|sire/.test(code)) return "راجع بيانات الأبوين: يجب أن يكونا من المزرعة والنوع نفسيهما، وبالجنس المناسب.";
  if (/precision|decimal|quantity|cost/.test(code)) return "راجع الأرقام: الكمية موجبة، حتى 6 منازل للكيلوغرام أو 3 للغرام، والتكلفة حتى منزلتين.";
  if (/idempotency/.test(code)) return "تعذر تأكيد هذه المحاولة بسبب تعارض في سجل الطلب. تحقّق من السجلات قبل إنشاء طلب جديد.";
  if (error.status === 404) return "هذا السجل غير متاح في المزرعة الحالية. حدّث السجلات ثم حاول مجددًا.";
  if (error.status === 409) return "تعارض الطلب مع الحالة الحالية للسجل. حدّث السجلات وراجع البيانات قبل المحاولة مجددًا.";
  if (error.status === 422 || error.status === 400) return "تعذر قبول البيانات. راجع الحقول المطلوبة والتواريخ والكميات ثم أعد الحفظ.";
  if (error.status === 429) return "هناك طلبات كثيرة حاليًا. انتظر قليلًا ثم أعد المحاولة.";
  return "الخدمة غير متاحة مؤقتًا. أعد المحاولة بعد قليل.";
}

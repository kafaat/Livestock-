export class InputError extends Error {
  constructor(field, message) { super(message); this.name = "InputError"; this.field = field; }
}

const arabic = "٠١٢٣٤٥٦٧٨٩";
const eastern = "۰۱۲۳۴۵۶۷۸۹";

export function asciiDigits(value) {
  return String(value ?? "").replace(/[٠-٩]/g, digit => String(arabic.indexOf(digit)))
    .replace(/[۰-۹]/g, digit => String(eastern.indexOf(digit))).replace(/٫/g, ".");
}

export function decimal(value, field, { scale, positive = true } = {}) {
  const result = asciiDigits(value).trim();
  if (!/^\d+(?:\.\d+)?$/.test(result)) {
    throw new InputError(field, "أدخل رقمًا عشريًا دون فواصل آلاف أو أسس، مثل 12.50.");
  }
  const [whole, fraction = ""] = result.split(".");
  if (fraction.length > scale) throw new InputError(field, `يسمح هذا الحقل بحد أقصى ${scale} منازل عشرية.`);
  if (positive && !/[1-9]/.test(whole + fraction)) throw new InputError(field, "يجب أن تكون الكمية أكبر من صفر.");
  // Keep decimal precision as text while matching the server's canonical integer part.
  const normalizedWhole = whole.replace(/^0+(?=\d)/, "");
  return normalizedWhole + (result.includes(".") ? `.${fraction}` : "");
}

function boundedText(value, field, { maxLength, rejectOther = false, normalizedLimit = false } = {}) {
  if (maxLength !== undefined && [...value].length > maxLength) {
    throw new InputError(field, `يجب ألا يتجاوز هذا الحقل ${maxLength} محرفًا.`);
  }
  const inspected = normalizedLimit ? value.normalize("NFKC").trim() : value;
  if (normalizedLimit && [...inspected].length > maxLength) {
    throw new InputError(field, `الوسم بعد توحيد أحرفه يتجاوز ${maxLength} محرفًا. استخدم وسمًا أقصر.`);
  }
  if (rejectOther && /\p{C}/u.test(inspected)) {
    throw new InputError(field, "لا تُقبل أحرف التحكم أو التنسيق غير المرئية في هذا الحقل.");
  }
  return value;
}

function required(value, field, label, limits = {}) {
  const result = String(value ?? "").trim();
  if (!result) throw new InputError(field, `أدخل ${label}.`);
  return boundedText(result, field, limits);
}

function choice(value, options, field) {
  if (!options.includes(value)) throw new InputError(field, "اختر قيمة من القائمة.");
  return value;
}

function nullable(value, field, limits = {}) {
  const result = String(value ?? "").trim();
  return result ? boundedText(result, field, limits) : null;
}

function integer(value, field) {
  const text = asciiDigits(value).trim();
  if (!/^\d+$/.test(text)) throw new InputError(field, "أدخل عددًا صحيحًا غير سالب.");
  const result = Number(text);
  if (!Number.isSafeInteger(result)) throw new InputError(field, "هذا العدد أكبر من الحد الذي يمكن إدخاله بدقة.");
  return result;
}

export function calendarDate(value, field) {
  const text = String(value || "");
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text);
  if (!match) throw new InputError(field, "أدخل تاريخًا صحيحًا بالسنة والشهر واليوم.");
  const [year, month, day] = match.slice(1).map(Number);
  const parsed = new Date(`${text}T12:00:00Z`);
  if (year < 1 || Number.isNaN(parsed.getTime()) || parsed.getUTCFullYear() !== year || parsed.getUTCMonth() !== month - 1 || parsed.getUTCDate() !== day) {
    throw new InputError(field, "هذا التاريخ غير موجود في التقويم.");
  }
  return text;
}

/** Date-only birth rules use the service's UTC calendar day, regardless of local midnight. */
export function utcCalendarDate(date = new Date()) {
  return date.toISOString().slice(0, 10);
}

function daysSinceCalendarStart(value) {
  const [year, month, day] = value.split("-").map(Number);
  const previous = year - 1;
  const beforeMonth = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  return previous * 365 + Math.floor(previous / 4) - Math.floor(previous / 100) + Math.floor(previous / 400)
    + beforeMonth[month - 1] + (leap && month > 2 ? 1 : 0) + day - 1;
}

const pad = number => String(number).padStart(2, "0");

export function localDateTimeValue(date = new Date()) {
  return `${String(date.getFullYear()).padStart(4, "0")}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

export function localDateTimeToOffset(value, field = "observed_at") {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(String(value));
  if (!match) throw new InputError(field, "أدخل التاريخ والوقت كاملين.");
  const [year, month, day, hour, minute, second = 0] = match.slice(1).map(part => part === undefined ? 0 : Number(part));
  const date = new Date(0);
  date.setFullYear(year, month - 1, day);
  date.setHours(hour, minute, second, 0);
  if (year < 1 || date.getFullYear() !== year || date.getMonth() !== month - 1 || date.getDate() !== day || date.getHours() !== hour || date.getMinutes() !== minute || date.getSeconds() !== second) {
    throw new InputError(field, "التاريخ أو الوقت غير صالح في المنطقة الزمنية لجهازك. راجعه قبل الحفظ.");
  }
  const offset = -date.getTimezoneOffset();
  const sign = offset >= 0 ? "+" : "-";
  const absolute = Math.abs(offset);
  return `${String(year).padStart(4, "0")}-${pad(month)}-${pad(day)}T${pad(hour)}:${pad(minute)}:${pad(second)}${sign}${pad(Math.floor(absolute / 60))}:${pad(absolute % 60)}`;
}

// Compare scaled integer digits, never an IEEE-754 monetary/stock approximation.
const MAX_OPERATION_INTEGER = "9223372036854775807";

function operationAmount(value, scale, field) {
  if (value.length > 80) throw new InputError(field, "القيمة أطول من الحد المسموح. أدخل قيمة أقصر.");
  const [whole, fraction = ""] = value.split(".");
  const scaled = (whole + fraction.padEnd(scale, "0")).replace(/^0+(?=\d)/, "");
  if (scaled.length > MAX_OPERATION_INTEGER.length || (scaled.length === MAX_OPERATION_INTEGER.length && scaled > MAX_OPERATION_INTEGER)) {
    throw new InputError(field, "القيمة تتجاوز أكبر كمية أو مبلغ يمكن حفظه. راجعها قبل المتابعة.");
  }
  return value;
}

function quantity(values, { operations = false } = {}) {
  const unit = choice(values.unit, ["kg", "g"], "unit");
  const scale = unit === "kg" ? 6 : 3;
  const value = decimal(values.quantity, "quantity", { scale });
  if (operations) operationAmount(value, scale, "quantity");
  else if (value.length > 128) throw new InputError("quantity", "قيمة الوزن أطول من الحد المسموح وهو 128 محرفًا.");
  return { quantity: value, unit };
}

export function animalPayload(values) {
  const mode = choice(values.birth_mode, ["known", "estimated", "unknown"], "birth_mode");
  let birth = { mode };
  if (mode === "known") birth.date = calendarDate(values.birth_date, "birth_date");
  if (mode === "estimated") {
    const minimum_days = integer(values.minimum_days, "minimum_days");
    const maximum_days = integer(values.maximum_days, "maximum_days");
    if (maximum_days < minimum_days) throw new InputError("maximum_days", "الحد الأعلى للعمر يجب أن يساوي الحد الأدنى أو يزيد عليه.");
    const as_of = calendarDate(values.as_of, "as_of");
    if (maximum_days > daysSinceCalendarStart(as_of)) throw new InputError("maximum_days", "نطاق العمر يمتد إلى ما قبل بداية التقويم المدعوم (0001-01-01). راجع تاريخ التقدير والحد الأعلى للعمر.");
    birth = { mode, minimum_days, maximum_days, as_of, source: required(values.birth_source, "birth_source", "مصدر تقدير العمر", { maxLength: 500, rejectOther: true }) };
  }
  return {
    tag: nullable(values.tag, "tag", { maxLength: 100, rejectOther: true, normalizedLimit: true }),
    species: choice(values.species, ["cattle", "sheep", "goat"], "species"),
    sex: choice(values.sex, ["female", "male", "unknown"], "sex"),
    breed: nullable(values.breed, "breed", { maxLength: 160, rejectOther: true }), birth, dam_id: nullable(values.dam_id), sire_id: nullable(values.sire_id),
  };
}

export function weightPayload(values) {
  return { ...quantity(values), observed_at: localDateTimeToOffset(values.observed_at, "observed_at"),
    method: required(values.method, "method", "طريقة القياس", { maxLength: 200, rejectOther: true }), source: required(values.source, "source", "مصدر القياس", { maxLength: 500, rejectOther: true }),
    measurement_basis:choice(values.measurement_basis||'unknown',['measured','estimated','unknown'],'measurement_basis'),
    purpose:values.purpose?choice(values.purpose,['routine','weaning','sale','other'],'purpose'):null,
    calibration_ref:nullable(values.calibration_ref,'calibration_ref',{maxLength:500,rejectOther:true}) };
}

export function lotPayload(values) {
  const currency = String(values.currency || "").trim().toUpperCase();
  if (!["SAR", "YER", "USD", "EUR", "AED", "QAR"].includes(currency)) throw new InputError("currency", "اختر عملة الدفعة من قائمة العملات المدعومة.");
  return { name: required(values.name, "name", "اسم دفعة العلف", { maxLength: 200 }), ...quantity(values, { operations: true }),
    total_cost: operationAmount(decimal(values.total_cost, "total_cost", { scale: 2, positive: false }), 2, "total_cost"), currency,
    received_at: localDateTimeToOffset(values.received_at, "received_at") };
}

export function issuePayload(values) {
  return { lot_id: required(values.lot_id, "lot_id", "دفعة العلف"), animal_id: required(values.animal_id, "animal_id", "الحيوان"),
    ...quantity(values, { operations: true }), occurred_at: localDateTimeToOffset(values.occurred_at, "occurred_at"), note: nullable(values.note, "note", { maxLength: 2000 }) };
}

export function voidPayload(values) {
  const expected_version = integer(values.expected_version, "expected_version");
  if (expected_version < 1) throw new InputError("expected_version", "تعذر قراءة إصدار السجل. أغلق النافذة وحدّث السجلات.");
  return { expected_version, reason: required(values.reason, "reason", "سبب الإبطال", { maxLength: 1000 }) };
}

/** Group characters only: never convert quantities or money through binary floats. */
export function formatDecimal(value) {
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? ""));
  if (!match) return "غير متاح";
  return `${match[1]}${match[2].replace(/\B(?=(\d{3})+(?!\d))/g, "٬")}${match[3] === undefined ? "" : `٫${match[3]}`}`;
}

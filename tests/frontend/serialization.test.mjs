import test from "node:test";
import assert from "node:assert/strict";
import { InputError, decimal, calendarDate, localDateTimeToOffset, localDateTimeValue, animalPayload, weightPayload, lotPayload, issuePayload, voidPayload, formatDecimal } from "../../services/web/static/serialization.mjs";

const animal = { tag: " A-001 ", species: "cattle", sex: "unknown", breed: "", birth_mode: "unknown", dam_id: "", sire_id: "" };
const at = "2026-12-01T10:20:30";

test("unknown birth remains unknown, with explicit nullable optional fields", () => {
  const payload = animalPayload({ ...animal, birth_date: "2020-01-01", minimum_days: "10", maximum_days: "20" });
  assert.deepEqual(payload, { tag: "A-001", species: "cattle", sex: "unknown", breed: null, birth: { mode: "unknown" }, dam_id: null, sire_id: null });
});

test("known and estimated birth serialize as their exact discriminated contracts", () => {
  assert.deepEqual(animalPayload({ ...animal, birth_mode: "known", birth_date: "2024-02-29" }).birth, { mode: "known", date: "2024-02-29" });
  assert.deepEqual(animalPayload({ ...animal, birth_mode: "estimated", minimum_days: "٠", maximum_days: "٣٠", as_of: "2026-12-01", birth_source: " سجل المربي " }).birth,
    { mode: "estimated", minimum_days: 0, maximum_days: 30, as_of: "2026-12-01", source: "سجل المربي" });
  const parents = animalPayload({ ...animal, dam_id: "dam", sire_id: "sire", breed: "محلية" });
  assert.equal(parents.dam_id, "dam"); assert.equal(parents.sire_id, "sire"); assert.equal(parents.breed, "محلية");
});

test("invalid calendar days and fabricated age ranges are rejected", () => {
  for (const date of ["2026-02-29", "2026-04-31", "2026-13-01", "2026-00-01", "2026-01-00", "0000-01-01", "01/02/2026"]) assert.throws(() => calendarDate(date, "birth_date"), InputError);
  assert.throws(() => animalPayload({ ...animal, birth_mode: "estimated", minimum_days: "20", maximum_days: "10", as_of: "2026-12-01", birth_source: "مصدر" }), error => error.field === "maximum_days");
  assert.throws(() => animalPayload({ ...animal, birth_mode: "estimated", minimum_days: "1.5", maximum_days: "10", as_of: "2026-12-01", birth_source: "مصدر" }), InputError);
});

test("exact decimals accept Arabic digits without binary conversion", () => {
  assert.equal(decimal(" ١٢٫١٢٣٤٥٦ ", "quantity", { scale: 6 }), "12.123456");
  assert.equal(decimal("۱۲.۵۰", "cost", { scale: 2 }), "12.50");
  assert.equal(decimal("9007199254740993.01", "cost", { scale: 2 }), "9007199254740993.01");
  assert.equal(decimal("0.00", "cost", { scale: 2, positive: false }), "0.00");
});

test("zero quantities, exponents, signs, separators and excess precision are rejected", () => {
  for (const input of ["0", "0.000000", "1e3", "NaN", "Infinity", "+1", "-1", "1,000", "١٬٠٠٠", "1.", ".5", "1.0000000"]) assert.throws(() => decimal(input, "quantity", { scale: 6 }), InputError);
  assert.throws(() => decimal("1.0010", "quantity", { scale: 3 }), InputError);
});

test("weights keep original units and exact strings and require source and method", () => {
  const result = weightPayload({ quantity: "0.001", unit: "g", observed_at: at, method: " ميزان ", source: " قياس مباشر " });
  assert.equal(result.quantity, "0.001"); assert.equal(result.unit, "g"); assert.equal(result.method, "ميزان"); assert.equal(result.source, "قياس مباشر");
  assert.match(result.observed_at, /^2026-12-01T10:20:30[+-]\d{2}:\d{2}$/);
  assert.throws(() => weightPayload({ quantity: "0.0001", unit: "g", observed_at: at, method: "m", source: "s" }), InputError);
  assert.throws(() => weightPayload({ quantity: "1", unit: "kg", observed_at: at, method: "", source: "s" }), error => error.field === "method");
});

test("receipts require a supported two-decimal currency and preserve zero costs", () => {
  const values = { name: " دفعة 1 ", quantity: "1.000001", unit: "kg", total_cost: "0.00", currency: "sar", received_at: at };
  const result = lotPayload(values);
  assert.equal(result.name, "دفعة 1"); assert.equal(result.total_cost, "0.00"); assert.equal(result.currency, "SAR");
  for (const currency of ["SAR", "YER", "USD", "EUR", "AED", "QAR"]) assert.equal(lotPayload({ ...values, currency }).currency, currency);
  for (const currency of ["BHD", "KWD", "OMR", "JPY", "XXX", "", "US"]) assert.throws(() => lotPayload({ ...values, currency }), error => error.field === "currency");
  assert.throws(() => lotPayload({ ...values, total_cost: "1.001" }), InputError);
});

test("issue notes are explicit nulls and voids require the reviewed version and reason", () => {
  const result = issuePayload({ lot_id: "lot", animal_id: "animal", quantity: "0.100001", unit: "kg", occurred_at: at, note: " " });
  assert.equal(result.note, null); assert.equal(result.lot_id, "lot"); assert.equal(result.animal_id, "animal");
  assert.deepEqual(voidPayload({ expected_version: "١", reason: " خطأ في اختيار الحيوان " }), { expected_version: 1, reason: "خطأ في اختيار الحيوان" });
  assert.throws(() => voidPayload({ expected_version: "0", reason: "سبب" }), InputError);
  assert.throws(() => voidPayload({ expected_version: "1", reason: " " }), error => error.field === "reason");
});

test("local times serialize with an explicit UTC offset and invalid times are rejected", () => {
  const previous = process.env.TZ;
  try {
    process.env.TZ = "UTC";
    assert.equal(localDateTimeToOffset(at), "2026-12-01T10:20:30+00:00");
    assert.equal(localDateTimeToOffset("2026-12-01T10:20"), "2026-12-01T10:20:00+00:00");
    assert.equal(localDateTimeValue(new Date("2026-12-01T10:20:30Z")), at);
    for (const invalid of ["2026-02-30T10:20", "2026-12-01T24:00", "2026-12-01T10:60", "2026-12-01", "2026-12-01T10:20Z"]) assert.throws(() => localDateTimeToOffset(invalid), InputError);
    process.env.TZ = "Asia/Riyadh";
    assert.equal(localDateTimeToOffset(at), "2026-12-01T10:20:30+03:00");
    process.env.TZ = "America/New_York";
    assert.equal(localDateTimeToOffset(at), "2026-12-01T10:20:30-05:00");
    assert.throws(() => localDateTimeToOffset("2026-03-08T02:30"), InputError);
  } finally { if (previous === undefined) delete process.env.TZ; else process.env.TZ = previous; }
});

test("display formatting preserves giant amounts and trailing fractional zeros", () => {
  assert.equal(formatDecimal("9007199254740993.01"), "9٬007٬199٬254٬740٬993٫01");
  assert.equal(formatDecimal("0.000001"), "0٫000001");
  assert.equal(formatDecimal("12.00"), "12٫00");
  assert.equal(formatDecimal("<script>"), "غير متاح");
});

import test from "node:test";
import assert from "node:assert/strict";
import { animalPayload, weightPayload, lotPayload, issuePayload, voidPayload, utcCalendarDate } from "../../services/web/static/serialization.mjs";
import { originalQuantityFact, originalCostFact, recordAuditFacts } from "../../services/web/static/views.mjs";

// Pure serializer/presentation-data unit tests. No DOM/browser or network simulation.
const at = "2026-12-01T10:20:30";
const animal = { tag: "A-1", species: "cattle", sex: "unknown", birth_mode: "unknown", breed: "", dam_id: "", sire_id: "" };
const estimate = { ...animal, birth_mode: "estimated", minimum_days: "0", maximum_days: "30", as_of: "2026-12-01", birth_source: "سجل المربي" };
const weight = { quantity: "1", unit: "kg", observed_at: at, method: "ميزان", source: "قياس مباشر" };
const lot = { name: "دفعة", quantity: "1", unit: "kg", total_cost: "0.00", currency: "SAR", received_at: at };
const issue = { lot_id: "10000000-0000-4000-8000-000000000001", animal_id: "10000000-0000-4000-8000-000000000002", quantity: "1", unit: "kg", occurred_at: at, note: null };
const rejectsField = (run, field) => assert.throws(run, error => error.name === "InputError" && error.field === field);

test("Ops kilogram inputs accept signed-64-bit milligram maximum and reject the next milligram exactly", () => {
  const maximum = "9223372036854.775807";
  const overflow = "9223372036854.775808";
  assert.equal(lotPayload({ ...lot, quantity: maximum }).quantity, maximum);
  assert.equal(issuePayload({ ...issue, quantity: maximum }).quantity, maximum);
  rejectsField(() => lotPayload({ ...lot, quantity: overflow }), "quantity");
  rejectsField(() => issuePayload({ ...issue, quantity: overflow }), "quantity");
});

test("Ops gram inputs enforce the same integer stock bound without float rounding", () => {
  const maximum = "9223372036854775.807";
  assert.equal(lotPayload({ ...lot, quantity: maximum, unit: "g" }).quantity, maximum);
  assert.equal(issuePayload({ ...issue, quantity: maximum, unit: "g" }).unit, "g");
  rejectsField(() => lotPayload({ ...lot, quantity: "9223372036854775.808", unit: "g" }), "quantity");
  rejectsField(() => issuePayload({ ...issue, quantity: "9223372036854775.808", unit: "g" }), "quantity");
});

test("cost boundary is exact to the cent and existing decimal normalization remains intact", () => {
  assert.equal(lotPayload({ ...lot, total_cost: "92233720368547758.07" }).total_cost, "92233720368547758.07");
  rejectsField(() => lotPayload({ ...lot, total_cost: "92233720368547758.08" }), "total_cost");
  const normalized = lotPayload({ ...lot, quantity: "0001.000001", total_cost: "00012.50" });
  assert.equal(normalized.quantity, "1.000001");
  assert.equal(normalized.total_cost, "12.50");
  assert.equal(lotPayload(lot).total_cost, "0.00");
});

test("Herd weights retain their independent text bound and are not restricted to Operations integer stock", () => {
  const outsideOpsBound = "9223372036854.775808";
  assert.equal(weightPayload({ ...weight, quantity: outsideOpsBound }).quantity, outsideOpsBound);
  assert.equal(weightPayload({ ...weight, quantity: "1".repeat(128) }).quantity.length, 128);
  rejectsField(() => weightPayload({ ...weight, quantity: "1".repeat(129) }), "quantity");
});

test("API text limits count Unicode code points and reject precisely the first excess character", () => {
  const cases = [
    ["tag", 100, animalPayload, animal],
    ["breed", 160, animalPayload, animal],
    ["birth_source", 500, animalPayload, estimate],
    ["method", 200, weightPayload, weight],
    ["source", 500, weightPayload, weight],
    ["name", 200, lotPayload, lot],
    ["note", 2000, issuePayload, issue],
    ["reason", 1000, voidPayload, { expected_version: "1", reason: "تصحيح" }],
  ];
  for (const [field, maximum, serialize, base] of cases) {
    assert.doesNotThrow(() => serialize({ ...base, [field]: "🧪".repeat(maximum) }), field);
    rejectsField(() => serialize({ ...base, [field]: "🧪".repeat(maximum + 1) }), field);
  }
});

test("normalized tag expansion and Herd formatting/control restrictions match the API", () => {
  assert.equal(animalPayload({ ...animal, tag: "ﬀ".repeat(50) }).tag, "ﬀ".repeat(50));
  rejectsField(() => animalPayload({ ...animal, tag: "ﬀ".repeat(51) }), "tag");
  rejectsField(() => animalPayload({ ...animal, breed: "محلية\u200b" }), "breed");
  rejectsField(() => weightPayload({ ...weight, method: "قياس\nمباشر" }), "method");
  rejectsField(() => animalPayload({ ...estimate, birth_source: "سجل\u200fالمربي" }), "birth_source");
  const reason = "تصحيح <img src=x onerror=alert(1)>\nالكمية الأصلية محفوظة";
  assert.equal(voidPayload({ expected_version: "1", reason }).reason, reason);
  assert.equal(issuePayload({ ...issue, note: reason }).note, reason);
});

test("birth form cutoff follows UTC across both sides of local midnight", () => {
  assert.equal(utcCalendarDate(new Date("2026-12-07T00:30:00+14:00")), "2026-12-06");
  assert.equal(utcCalendarDate(new Date("2026-12-06T23:30:00-11:00")), "2026-12-07");
  assert.equal(utcCalendarDate(new Date("2026-12-07T00:00:00Z")), "2026-12-07");
});

test("estimated age cannot underflow the Gregorian year-one calendar, including century rules", () => {
  const boundaries = [
    ["0001-01-01", 0], ["0001-01-02", 1], ["0004-03-01", 1155],
    ["0100-03-01", 36218], ["0400-03-01", 145791], ["9999-12-31", 3652058],
  ];
  for (const [as_of, maximum] of boundaries) {
    const accepted = animalPayload({ ...estimate, as_of, maximum_days: String(maximum) });
    assert.equal(accepted.birth.maximum_days, maximum, as_of);
    rejectsField(() => animalPayload({ ...estimate, as_of, maximum_days: String(maximum + 1) }), "maximum_days");
  }
  rejectsField(() => animalPayload({ ...estimate, maximum_days: "9007199254740991" }), "maximum_days");
});

test("view audit projection retains the literal reason, both actors and both timestamps", () => {
  const record = {
    state: "voided", recorded_at: "2026-12-01T10:20:30+03:00", recorded_by: "actor-original",
    void_reason: "تصحيح <script>literal text</script>\nسطر ثان", voided_at: "2026-12-02T09:10:11Z", voided_by: "actor-void",
  };
  const facts = new Map(recordAuditFacts(record).map(item => [item.field, item]));
  for (const field of ["recorded_at", "recorded_by", "void_reason", "voided_at", "voided_by"]) assert.equal(facts.get(field).value, record[field]);
  assert.equal(facts.get("void_reason").kind, "text");
  assert.equal(facts.get("voided_at").kind, "time");
  assert.deepEqual(recordAuditFacts({ ...record, state: "active" }).map(item => item.field), ["recorded_at", "recorded_by"]);
});

test("view original-value projection preserves grams and exact cost without fabricating legacy values", () => {
  const record = { opening_quantity_kg: "1.000001", original_quantity: "1000.001", original_unit: "g", total_cost: "12.50", original_total_cost: "12.5" };
  assert.deepEqual(originalQuantityFact(record), { quantity: "1000.001", unit: "g" });
  assert.equal(originalCostFact(record), "12.5");
  assert.equal(originalCostFact({ original_total_cost: "92233720368547758.07" }), "92233720368547758.07");
  assert.equal(originalQuantityFact({ quantity_kg: "1.000001" }), null);
  assert.equal(originalQuantityFact({ original_quantity: "1", original_unit: "lb" }), null);
  assert.equal(originalCostFact({ total_cost: "12.50" }), null);
  assert.ok(recordAuditFacts({ state: "voided" }).every(item => item.value === null));
});

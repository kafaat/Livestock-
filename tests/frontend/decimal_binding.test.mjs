import test from "node:test";
import assert from "node:assert/strict";
import { lotPayload } from "../../services/web/static/serialization.mjs";

test("Arabic decimal inputs with leading zeros serialize to backend canonical numbers", () => {
  const body = lotPayload({name:"علف",quantity:"٠٠٥٫٢٠",unit:"kg",total_cost:"٠٥٢٫٠٠",currency:"SAR",received_at:"2026-12-05T10:00:00"});
  assert.equal(body.quantity,"5.20");
  assert.equal(body.total_cost,"52.00");
});

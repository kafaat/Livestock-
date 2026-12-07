import test from "node:test";
import assert from "node:assert/strict";
import { IntentLedger, IntentConflictError, EpochGuard } from "../../services/web/static/intent.mjs";

const setup = () => { let serial = 0; return new IntentLedger(() => `intent-key-${++serial}`); };

test("an uncertain retry preserves its exact payload and key after caller mutation", () => {
  const ledger = setup(); const payload = { quantity: "0.100001", note: null, birth: { mode: "unknown" } };
  const intent = ledger.prepare("session1:farm1", "issue", "/api/farms/farm1/feed-issues", payload, "صرف علف", [["الكمية", "0.100001"]]);
  const body = intent.body; const key = intent.key;
  payload.quantity = "9"; payload.birth.mode = "known";
  ledger.start(intent, "session1:farm1"); ledger.uncertain(intent);
  ledger.start(intent, "session1:farm1");
  assert.equal(intent.body, body); assert.equal(intent.key, key);
  assert.equal(JSON.parse(intent.body).birth.mode, "unknown");
  assert.equal(ledger.get("session1:farm1", "issue").state, "sending");
  assert.throws(() => { intent.body = "changed"; }, TypeError);
});

test("editing a pending action cannot silently reuse the old key or create another", () => {
  const ledger = setup();
  const intent = ledger.prepare("s:f", "lot", "/api/farms/f/feed-lots", { quantity: "1" }, "استلام");
  ledger.start(intent, "s:f"); ledger.uncertain(intent);
  for (const quantity of ["1", "2"]) assert.throws(() => ledger.prepare("s:f", "lot", intent.path, { quantity }, "استلام"), IntentConflictError);
  assert.equal(ledger.all().length, 1);
});

test("concurrent send and cancellation while sending are rejected", () => {
  const ledger = setup(); const intent = ledger.prepare("s:f", "animal", "/api/farms/f/animals", { tag: "A" }, "حيوان");
  ledger.start(intent, "s:f");
  assert.throws(() => ledger.start(intent, "s:f"), IntentConflictError);
  assert.throws(() => ledger.cancel(intent), IntentConflictError);
});

test("farm changes isolate pending requests and returning can retry the same intent", () => {
  const ledger = setup(); const first = ledger.prepare("s:farmA", "issue", "/api/farms/farmA/feed-issues", { quantity: "1" }, "صرف");
  ledger.start(first, "s:farmA"); ledger.uncertain(first);
  assert.throws(() => ledger.start(first, "s:farmB"), IntentConflictError);
  assert.deepEqual(ledger.list("s:farmB"), []);
  const second = ledger.prepare("s:farmB", "issue", "/api/farms/farmB/feed-issues", { quantity: "1" }, "صرف");
  assert.notEqual(first.key, second.key);
  ledger.start(first, "s:farmA"); assert.equal(ledger.entry(first).retrying, true);
});

test("retired sessions cannot replay intents into a later account session", () => {
  const ledger = setup(); const old = ledger.prepare("1:farm", "lot", "/api/farms/farm/feed-lots", { quantity: "1" }, "استلام");
  ledger.start(old, "1:farm"); ledger.uncertain(old); ledger.retireSession("1:");
  assert.throws(() => ledger.start(old, "1:farm"), IntentConflictError);
  assert.throws(() => ledger.start(old, "2:farm"), IntentConflictError);
  assert.deepEqual(ledger.list("1:farm"), []);
  assert.equal(ledger.hasPending(), true);
  const fresh = ledger.prepare("2:farm", "lot", old.path, { quantity: "1" }, "استلام");
  assert.notEqual(fresh.key, old.key);
  ledger.clearRetired(); assert.equal(ledger.all().length, 1);
});

test("a rejection of a first attempt is final, while rejection during retry keeps uncertainty", () => {
  const ledger = setup(); const first = ledger.prepare("s:f", "lot", "/api/farms/f/feed-lots", {}, "استلام");
  ledger.start(first, "s:f"); ledger.reject(first); assert.equal(ledger.hasPending(), false);
  const retry = ledger.prepare("s:f", "lot", first.path, {}, "استلام");
  ledger.start(retry, "s:f"); ledger.uncertain(retry); ledger.start(retry, "s:f"); ledger.reject(retry);
  assert.equal(ledger.entry(retry).state, "uncertain");
});

test("only explicit completion or cancellation releases an unresolved action", () => {
  const ledger = setup(); const first = ledger.prepare("s:f", "lot", "/api/farms/f/feed-lots", {}, "استلام");
  ledger.start(first, "s:f"); ledger.uncertain(first); ledger.cancel(first);
  const second = ledger.prepare("s:f", "lot", first.path, {}, "استلام");
  assert.notEqual(first.key, second.key);
  ledger.start(second, "s:f"); ledger.complete(second); assert.equal(ledger.hasPending(), false);
});

test("invalidating a generation rejects late farm, session and selection responses", () => {
  const guard = new EpochGuard(); const first = guard.capture();
  assert.equal(guard.current(first), true);
  guard.advance(); const second = guard.capture();
  assert.equal(guard.current(first), false); assert.equal(guard.current(second), true);
  guard.advance(); assert.equal(guard.current(second), false);
});

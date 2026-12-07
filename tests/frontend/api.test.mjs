import test from "node:test";
import assert from "node:assert/strict";
import { ApiClient, ApiError, UncertainResultError, friendlyError } from "../../services/web/static/api.mjs";

const response = (body, status = 200) => ({ status, ok: status >= 200 && status < 300, json: async () => body });
const write = { method: "POST", body: '{"quantity":"0.100001","unit":"kg"}', csrf: "test-csrf", key: "test-key-0001", mutation: true };

test("domain mutations send the exact frozen body and scoped headers to the same-origin BFF", async () => {
  let observed;
  const client = new ApiClient(async (path, options) => { observed = { path, options }; return response({ id: "receipt" }, 201); });
  assert.deepEqual(await client.request("/api/farms/farm/animals/animal/weights", write), { id: "receipt" });
  assert.equal(observed.path, "/api/farms/farm/animals/animal/weights");
  assert.equal(observed.options.body, write.body);
  assert.equal(observed.options.headers["X-CSRF-Token"], "test-csrf");
  assert.equal(observed.options.headers["Idempotency-Key"], "test-key-0001");
  assert.equal(observed.options.headers.Authorization, undefined);
  assert.equal(observed.options.credentials, "same-origin");
  assert.equal(observed.options.mode, "same-origin");
  assert.equal(observed.options.redirect, "error");
  assert.equal(observed.options.cache, "no-store");
});

test("foreign, protocol-relative and newline paths are rejected before fetch", async () => {
  let calls = 0;
  const client = new ApiClient(async () => { calls += 1; });
  for (const path of ["https://example.test/api/login", "//example.test/api/login", "/api//evil", "/api/\nlogin", "/api/\\evil", "/v1/login"]) {
    await assert.rejects(client.request(path), TypeError);
  }
  assert.equal(calls, 0);
});

test("domain writes cannot omit CSRF, a key or the frozen JSON body", async () => {
  const client = new ApiClient(async () => { throw new Error("must not fetch"); });
  for (const overrides of [{ csrf: "" }, { key: "" }, { body: { quantity: "1" } }, { method: "GET" }]) {
    await assert.rejects(client.request("/api/farms/f/feed-lots", { ...write, ...overrides }), TypeError);
  }
});

test("network rejection and abort preserve an uncertain write outcome", async () => {
  for (const cause of [new TypeError("network unavailable"), Object.assign(new Error("aborted"), { name: "AbortError" })]) {
    const client = new ApiClient(async () => { throw cause; });
    await assert.rejects(client.request("/api/farms/f/feed-issues", write), error => error instanceof UncertainResultError && error.cause === cause);
    await assert.rejects(client.request("/api/session"), error => error === cause);
  }
});

test("gateway and service 5xx responses are uncertain after a domain write", async () => {
  for (const status of [500, 502, 503, 504]) {
    const client = new ApiClient(async () => response({ error: { code: "upstream_timeout", message: "timeout" } }, status));
    await assert.rejects(client.request("/api/farms/f/feed-issues", write), UncertainResultError);
    await assert.rejects(client.request("/api/farms/f/feed-issues"), error => error instanceof ApiError && error.status === status);
  }
});

test("known client-side HTTP rejections preserve structured status and error code", async () => {
  const client = new ApiClient(async () => response({ error: { code: "insufficient_stock", message: "Too much", details: { remaining: "0.01" } } }, 409));
  await assert.rejects(client.request("/api/farms/f/feed-issues", write), error => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.status, 409); assert.equal(error.code, "insufficient_stock");
    assert.equal(error.details.remaining, "0.01");
    assert.match(friendlyError(error), /الرصيد/);
    return true;
  });
});

test("a lost or malformed receipt cannot become an invented write success", async () => {
  const invalidJSON = new ApiClient(async () => ({ status: 201, ok: true, json: async () => { throw new SyntaxError("invalid"); } }));
  await assert.rejects(invalidJSON.request("/api/farms/f/animals", write), UncertainResultError);
  for (const result of [null, "saved", [], {}, { id: 123 }]) {
    const client = new ApiClient(async () => response(result, 201));
    await assert.rejects(client.request("/api/farms/f/animals", write), UncertainResultError);
  }
});

test("logout's 204 is accepted without attempting to parse JSON", async () => {
  const client = new ApiClient(async () => ({ status: 204, ok: true, json: async () => { throw new Error("must not parse"); } }));
  assert.equal(await client.request("/api/logout", { method: "POST", csrf: "test" }), null);
  await assert.rejects(client.request("/api/farms/f/feed-issues", write), UncertainResultError);
});

test("friendly failures do not expose raw technical server details", () => {
  const secretDiagnostic = "database connection path /private/production.sqlite";
  const text = friendlyError(new ApiError(500, "db_failure", secretDiagnostic));
  assert.equal(text.includes(secretDiagnostic), false);
  assert.match(friendlyError(new ApiError(401, "bad_login"), { login: true }), /كلمة المرور/);
});

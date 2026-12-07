import test from "node:test";
import assert from "node:assert/strict";
import { ApiClient } from "../../services/web/static/api.mjs";

test("production logout helper satisfies BFF JSON and CSRF contract", async () => {
  let observed;
  const api = new ApiClient(async (path, options) => {
    observed = { path, options };
    return { status: 204, ok: true };
  });
  assert.equal(await api.logout("synthetic-csrf-token"), null);
  assert.equal(observed.path, "/api/logout");
  assert.equal(observed.options.method, "POST");
  assert.equal(observed.options.headers["Content-Type"], "application/json");
  assert.equal(observed.options.headers["X-CSRF-Token"], "synthetic-csrf-token");
  assert.equal(observed.options.body, "{}");
  assert.equal(observed.options.credentials, "same-origin");
});

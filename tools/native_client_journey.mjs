/** Native loopback HTTP witness using production client modules, without a DOM/browser. */
import { createHash, randomUUID } from "node:crypto";
import { appendFileSync, existsSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { ApiClient, ApiError, UncertainResultError } from "../services/web/static/api.mjs";
import { IntentLedger } from "../services/web/static/intent.mjs";
import {
  animalPayload, weightPayload, lotPayload, issuePayload, voidPayload, localDateTimeValue,
} from "../services/web/static/serialization.mjs";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const STATIC = join(ROOT, "services/web/static");
const GROUPS = {
  initial: ["static_assets_and_client_modules", "owner_login_session", "three_species_birth_modes",
    "individual_weights", "feed_receipt", "uncertain_issue_same_intent_replay", "second_issue_exact_balance",
    "overdraw_rejection", "void_original_exact_reversal", "viewer_denial", "other_farm_and_tenant_denial",
    "production_logout_revokes_session"],
  restart: ["owner_relogin", "persisted_animals_and_weights", "persisted_stock_issues_summary",
    "production_logout_revokes_session"],
};
const sha256 = value => createHash("sha256").update(value).digest("hex");
const canonical = value => Array.isArray(value) ? value.map(canonical) : value && typeof value === "object"
  ? Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])])) : value;

if (process.argv.length === 3 && process.argv[2] === "--catalog") {
  console.log(JSON.stringify(GROUPS));
} else {
  await run().catch(error => {
    // Failures within the journey are already recorded with redacted context.
    console.error(JSON.stringify({ runner: "native-client", status: "failed", error_type: error.name }));
    process.exitCode = 1;
  });
}

async function run() {
  if (process.argv.length !== 4 || process.argv[2] !== "--config") throw new Error("Use --config PATH or --catalog.");
  const config = JSON.parse(readFileSync(process.argv[3], "utf8"));
  if (!Object.hasOwn(GROUPS, config.phase)) throw new Error("Unsupported phase.");
  const origin = new URL(config.origin);
  if (origin.protocol !== "http:" || origin.hostname !== "127.0.0.1" || !origin.port
      || origin.username || origin.password || origin.pathname !== "/" || origin.search || origin.hash) {
    throw new Error("Only an explicit owned IPv4 loopback origin is permitted.");
  }
  const resultPath = config.result_path;
  const eventsPath = config.events_path;
  if (existsSync(resultPath) || existsSync(eventsPath)) throw new Error("Refusing to overwrite client evidence.");
  const secrets = [];
  const accounts = {};
  for (const [role, account] of Object.entries(config.accounts)) {
    const raw = readFileSync(account.password_file, "utf8");
    const password = raw.endsWith("\r\n") ? raw.slice(0, -2) : raw.endsWith("\n") ? raw.slice(0, -1) : raw;
    secrets.push(password, account.username);
    accounts[role] = { ...account, password };
  }
  const redact = value => {
    if (typeof value === "string") {
      let output = value;
      for (const secret of secrets) if (secret) output = output.split(secret).join("[redacted]");
      return output;
    }
    if (Array.isArray(value)) return value.map(redact);
    if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([key, item]) =>
      [key, /password|token|authorization|cookie|username/i.test(key) ? "[redacted]" : redact(item)]));
    return value;
  };
  const rememberSensitive = value => {
    if (!value || typeof value !== "object") return;
    for (const [key, item] of Object.entries(value)) {
      if (/token|password/i.test(key) && typeof item === "string") secrets.push(item);
      else rememberSensitive(item);
    }
  };
  const result = {
    runner: "production-js-client-over-native-http", phase: config.phase,
    started_at: new Date().toISOString(), status: "running", groups: [],
    boundary: "Node cookie-jar fetch adapter; no browser, DOM, rendering, Docker or PostgreSQL acceptance",
  };
  let current = null;
  const emit = event => appendFileSync(eventsPath, JSON.stringify(redact({ at: new Date().toISOString(), ...event })) + "\n", { mode: 0o600 });
  const save = () => writeFileSync(resultPath, JSON.stringify(redact(result), null, 2) + "\n", { mode: 0o600 });
  const check = (name, condition, facts = {}) => {
    if (!current) throw new Error("An assertion must belong to a started group.");
    const assertion = { name, passed: Boolean(condition), facts: redact(facts) };
    current.assertions.push(assertion);
    emit({ event: "assertion", id: current.id, ...assertion });
    if (!condition) throw new Error(name);
  };
  const equal = (name, actual, expected) => check(name,
    JSON.stringify(canonical(actual)) === JSON.stringify(canonical(expected)), { actual, expected });
  const group = async (name, action) => {
    if (GROUPS[config.phase][result.groups.length] !== name) throw new Error("Assertion group order mismatch.");
    current = { id: `native.${config.phase}.${name}`, status: "running", assertions: [], started_at: new Date().toISOString() };
    const started = performance.now();
    emit({ event: "group_start", id: current.id });
    try {
      await action();
      if (!current.assertions.length) throw new Error("An assertion group cannot pass without assertions.");
      current.status = "passed";
    } catch (error) {
      current.status = "failed";
      current.error = { type: error.name, message: redact(error.message) };
      throw error;
    } finally {
      current.seconds = (performance.now() - started) / 1000;
      current.completed_at = new Date().toISOString();
      result.groups.push(current);
      emit({ event: "group_finish", ...current });
      current = null;
      save();
    }
  };

  class CookieAdapter {
    constructor(role) {
      this.role = role;
      this.jar = new Map();
      this.attributes = [];
      this.requests = [];
      this.discardPath = null;
      this.discarded = null;
    }
    async fetch(path, options = {}) {
      const url = new URL(path, origin);
      if (!path.startsWith("/") || path.startsWith("//") || url.origin !== origin.origin) throw new Error("Cross-origin request rejected by fixture.");
      const method = options.method || "GET";
      const headers = new Headers(options.headers || {});
      if (method === "POST") headers.set("Origin", origin.origin);
      if (this.jar.size) headers.set("Cookie", [...this.jar].map(([key, value]) => `${key}=${value}`).join("; "));
      const signals = [AbortSignal.timeout(4000), ...(options.signal ? [options.signal] : [])];
      const request = {
        role: this.role, group: current?.id, method, path,
        headers: Object.fromEntries(headers),
        body: path === "/api/login" ? { username: "[redacted]", password: "[redacted]" } : options.body ?? null,
      };
      let response;
      try {
        response = await globalThis.fetch(url, { ...options, method, headers,
          redirect: "error", signal: AbortSignal.any(signals) });
      } catch (error) {
        const trace = { ...request, transport_error: { type: error.name, message: error.message } };
        this.requests.push(trace);
        emit({ event: "http_request", ...trace });
        throw error;
      }
      const attributes = [];
      for (const header of response.headers.getSetCookie()) {
        const [pair, ...parts] = header.split(";").map(part => part.trim());
        const separator = pair.indexOf("=");
        const name = pair.slice(0, separator), value = pair.slice(separator + 1);
        if (name !== "livestock_local_session" || separator < 1) throw new Error("Unexpected cookie from local fixture.");
        if (value) secrets.push(value);
        const metadata = Object.fromEntries(parts.map(part => {
          const index = part.indexOf("=");
          return index < 0 ? [part.toLowerCase(), true] : [part.slice(0, index).toLowerCase(), part.slice(index + 1)];
        }));
        if (metadata["max-age"] === "0" || value === "") this.jar.delete(name);
        else this.jar.set(name, value);
        attributes.push({ name, ...metadata });
      }
      if (attributes.length) this.attributes = attributes;
      const bytes = Buffer.from(await response.clone().arrayBuffer());
      let body;
      try { body = JSON.parse(bytes.toString("utf8")); } catch { body = { bytes: bytes.length, sha256: sha256(bytes) }; }
      rememberSensitive(body);
      const trace = { ...request, response: { status: response.status, body,
        content_type: response.headers.get("content-type"), session_attributes: attributes } };
      this.requests.push(trace);
      emit({ event: "http_request", ...trace });
      if (this.discardPath === path && method === "POST" && response.status === 201) {
        this.discardPath = null;
        this.discarded = { path, key: headers.get("idempotency-key"), body: options.body, receipt: body, status: response.status };
        emit({ event: "client_response_discarded_after_live_success", ...this.discarded });
        throw new TypeError("Intentional client-side discard after the live server response.");
      }
      return response;
    }
    last() { return this.requests.at(-1); }
  }

  const clients = Object.fromEntries(Object.keys(accounts).map(role => {
    const adapter = new CookieAdapter(role);
    return [role, { role, adapter, api: new ApiClient(adapter.fetch.bind(adapter)), session: null }];
  }));
  const owner = clients.owner;
  const ledger = new IntentLedger(() => randomUUID());
  const farm = accounts.owner.farm_id;
  const base = `/api/farms/${farm}`;
  const state = { animals: [], weights: [], lot: null, firstIssue: null, secondIssue: null, currentLot: null, currentIssues: [], summary: null };
  const scope = client => `${client.session.user.id}:${accounts[client.role].farm_id}`;

  const expectApiError = async (name, action, status) => {
    let caught;
    try { await action(); } catch (error) { caught = error; }
    check(`${name}: ApiError`, caught instanceof ApiError, { received_type: caught?.name });
    equal(`${name}: HTTP status`, caught.status, status);
    return caught;
  };
  const login = async client => {
    const account = accounts[client.role];
    const receipt = await client.api.request("/api/login", {
      method: "POST", body: JSON.stringify({ username: account.username, password: account.password }),
    });
    equal(`${client.role} live login status`, client.adapter.last().response.status, 200);
    check(`${client.role} login omits bearer`, !Object.hasOwn(receipt, "access_token"));
    client.session = await client.api.request("/api/session");
    equal(`${client.role} farm and role`, client.session.farms.map(item => ({ id: item.id, role: item.role })),
      [{ id: account.farm_id, role: client.role === "viewer" ? "viewer" : "owner" }]);
    equal(`${client.role} tenant`, client.session.user.tenant_id, account.tenant_id);
    check(`${client.role} CSRF exists`, typeof client.session.csrf_token === "string" && client.session.csrf_token.length >= 20);
    equal(`${client.role} in-memory session count`, client.adapter.jar.size, 1);
    check(`${client.role} HttpOnly Strict cookie attributes`, client.adapter.attributes.some(item =>
      item.httponly === true && item.samesite?.toLowerCase() === "strict" && item.path === "/"));
  };
  const logout = async client => {
    const receipt = await client.api.logout(client.session.csrf_token);
    equal(`${client.role} production logout return`, receipt, null);
    equal(`${client.role} actual logout status`, client.adapter.last().response.status, 204);
    equal(`${client.role} actual logout body`, client.adapter.last().body, "{}");
    equal(`${client.role} cookie removed`, client.adapter.jar.size, 0);
    await expectApiError(`${client.role} session after logout`, () => client.api.request("/api/session"), 401);
  };
  const mutate = async (client, slot, path, payload, expectedStatus = 201) => {
    const intent = ledger.prepare(scope(client), slot, path, payload, `Synthetic ${slot}`);
    check(`${slot} production intent frozen`, Object.isFrozen(intent));
    emit({ event: "intent_prepared", scope: intent.scope, slot: intent.slot, path: intent.path, key: intent.key, body: intent.body });
    ledger.start(intent, scope(client));
    try {
      const receipt = await client.api.request(intent.path, { method: "POST", body: intent.body,
        key: intent.key, csrf: client.session.csrf_token, mutation: true });
      equal(`${slot} live mutation status`, client.adapter.last().response.status, expectedStatus);
      ledger.complete(intent);
      return receipt;
    } catch (error) {
      if (error instanceof UncertainResultError) ledger.uncertain(intent);
      else ledger.reject(intent);
      throw error;
    }
  };
  const time = daysAgo => localDateTimeValue(new Date(Date.now() - daysAgo * 86_400_000));
  const day = daysAgo => time(daysAgo).slice(0, 10);
  const readLot = async () => {
    const lots = (await owner.api.request(base + "/feed-lots")).items;
    equal("Exactly one feed lot", lots.length, 1);
    return lots[0];
  };

  try {
    if (config.phase === "initial") {
      await group("static_assets_and_client_modules", async () => {
        check("Production client and ledger imports", typeof ApiClient === "function" && typeof IntentLedger === "function");
        check("Production serializer imports", [animalPayload, weightPayload, lotPayload, issuePayload, voidPayload].every(value => typeof value === "function"));
        const response = await owner.adapter.fetch("/");
        equal("RTL HTML HTTP status", response.status, 200);
        const html = await response.text();
        check("HTML Arabic language", /<html\b[^>]*\blang=["']ar["']/i.test(html));
        check("HTML RTL direction", /<html\b[^>]*\bdir=["']rtl["']/i.test(html));
        equal("Served HTML matches local source", sha256(html), sha256(readFileSync(join(STATIC, "index.html"))));
        const names = readdirSync(STATIC).filter(name => name.endsWith(".mjs")).sort();
        check("Production import assets exist", ["api.mjs", "intent.mjs", "serialization.mjs"].every(name => names.includes(name)));
        for (const name of names) {
          const served = await owner.adapter.fetch(`/static/${name}`);
          equal(`${name} live asset status`, served.status, 200);
          equal(`${name} served SHA256`, sha256(Buffer.from(await served.arrayBuffer())), sha256(readFileSync(join(STATIC, name))));
        }
      });
      await group("owner_login_session", async () => {
        await expectApiError("No pre-existing owner session", () => owner.api.request("/api/session"), 401);
        await login(owner);
      });
      await group("three_species_birth_modes", async () => {
        const specs = [
          { tag: "SYNTHETIC-NATIVE-CATTLE", species: "cattle", sex: "female", birth_mode: "known", birth_date: day(500) },
          { tag: "SYNTHETIC-NATIVE-SHEEP", species: "sheep", sex: "male", birth_mode: "estimated", minimum_days: "١٠٠", maximum_days: "١٥٠", as_of: day(30), birth_source: "Synthetic documented estimate" },
          { tag: "SYNTHETIC-NATIVE-GOAT", species: "goat", sex: "unknown", birth_mode: "unknown" },
        ];
        for (const values of specs) {
          const payload = animalPayload({ breed: "", dam_id: "", sire_id: "", ...values });
          const animal = await mutate(owner, `animal-${values.species}`, base + "/animals", payload);
          equal(`${values.species} birth fact`, animal.birth, payload.birth);
          equal(`${values.species} scope`, animal.farm_id, farm);
          state.animals.push(animal);
        }
        const animals = (await owner.api.request(base + "/animals")).items;
        equal("Three stored species", animals.map(item => item.species).sort(), ["cattle", "goat", "sheep"]);
        equal("Three distinct animal IDs", new Set(animals.map(item => item.id)).size, 3);
      });
      await group("individual_weights", async () => {
        const inputs = [
          { quantity: "٠٤٥٠٫٢٥٠", unit: "kg", expected: "450.25" },
          { quantity: "٣٥٠٠٠", unit: "g", expected: "35" },
          { quantity: "٠٢٨٫١٢٥", unit: "kg", expected: "28.125" },
        ];
        for (const [index, animal] of state.animals.entries()) {
          const values = inputs[index];
          const payload = weightPayload({ ...values, observed_at: time(1), method: "Synthetic scale", source: "Native acceptance fixture" });
          const weight = await mutate(owner, `weight-${animal.species}`, base + `/animals/${animal.id}/weights`, payload);
          equal(`${animal.species} exact normalized weight`, weight.quantity_kg, values.expected);
          const listed = (await owner.api.request(base + `/animals/${animal.id}/weights`)).items;
          equal(`${animal.species} persisted weight`, listed, [weight]);
          state.weights.push({ animal_id: animal.id, items: listed });
        }
      });
      await group("feed_receipt", async () => {
        const payload = lotPayload({ name: "Synthetic native feed", quantity: "٠٠٥٫٢٠", unit: "kg",
          total_cost: "٠٥٢٫٠٠", currency: "SAR", received_at: time(2) });
        equal("Arabic quantity canonicalization", payload.quantity, "5.20");
        equal("Arabic money canonicalization", payload.total_cost, "52.00");
        state.lot = await mutate(owner, "feed-receipt", base + "/feed-lots", payload);
        equal("Opening feed quantity", state.lot.opening_quantity_kg, "5.2");
        equal("Opening acquisition cost", state.lot.total_cost, "52.00");
        equal("Receipt currency", state.lot.currency, "SAR");
        equal("Receipt original quantity visible", state.lot.original_quantity, "5.20");
        equal("Receipt original unit visible", state.lot.original_unit, "kg");
        equal("Receipt original total cost visible", state.lot.original_total_cost, "52.00");
        equal("Receipt creates no expense", await owner.api.request(base + "/cost-summary"),
          { by_currency: [{ currency: "SAR", acquisition_cost: "52.00", feed_expense: "0.00" }] });
      });
      await group("uncertain_issue_same_intent_replay", async () => {
        const payload = issuePayload({ lot_id: state.lot.id, animal_id: state.animals[0].id,
          quantity: "٢٫١", unit: "kg", occurred_at: time(1), note: "Synthetic lost receipt witness" });
        const intent = ledger.prepare(scope(owner), "uncertain-issue", base + "/feed-issues", payload, "Synthetic uncertain issue");
        const frozenBody = intent.body, frozenKey = intent.key;
        check("Initial intent is frozen", Object.isFrozen(intent));
        ledger.start(intent, scope(owner));
        owner.adapter.discardPath = intent.path;
        let caught;
        try {
          await owner.api.request(intent.path, { method: "POST", body: intent.body, key: intent.key,
            csrf: owner.session.csrf_token, mutation: true });
        } catch (error) { caught = error; }
        check("Production ApiClient marks outcome uncertain", caught instanceof UncertainResultError, { received_type: caught?.name });
        check("Discard followed actual live 201", owner.adapter.discarded?.status === 201);
        check("Live response contained a durable issue ID", typeof owner.adapter.discarded?.receipt?.id === "string");
        ledger.uncertain(intent);
        equal("Ledger uncertain state", ledger.get(intent.scope, intent.slot).state, "uncertain");
        check("Ledger retained the identical intent object", ledger.get(intent.scope, intent.slot).intent === intent);
        ledger.start(intent, scope(owner));
        state.firstIssue = await owner.api.request(intent.path, { method: "POST", body: intent.body,
          key: intent.key, csrf: owner.session.csrf_token, mutation: true });
        equal("Replay actual HTTP status", owner.adapter.last().response.status, 200);
        equal("Retry body unchanged", intent.body, frozenBody);
        equal("Retry key unchanged", intent.key, frozenKey);
        equal("Transport retry body unchanged", owner.adapter.last().body, owner.adapter.discarded.body);
        equal("Transport retry key unchanged", owner.adapter.last().headers["idempotency-key"], owner.adapter.discarded.key);
        equal("Replay returns original receipt", state.firstIssue, owner.adapter.discarded.receipt);
        equal("Issue original quantity visible", state.firstIssue.original_quantity, "2.1");
        equal("Issue original unit visible", state.firstIssue.original_unit, "kg");
        ledger.complete(intent);
        equal("Successful replay clears pending entry", ledger.list(scope(owner)).length, 0);
        const issues = (await owner.api.request(base + "/feed-issues")).items;
        equal("Only one issue effect after discarded response and replay", issues, [state.firstIssue]);
        const lot = await readLot();
        equal("One stock decrement after replay", lot.remaining_quantity_kg, "3.1");
        equal("One cost decrement after replay", lot.remaining_cost, "31.00");
      });
      await group("second_issue_exact_balance", async () => {
        state.secondIssue = await mutate(owner, "second-issue", base + "/feed-issues", issuePayload({
          lot_id: state.lot.id, animal_id: state.animals[1].id, quantity: "٣", unit: "kg",
          occurred_at: time(1), note: "Synthetic second issue",
        }));
        equal("Second issue cost", state.secondIssue.cost, "30.00");
        equal("Second issue original quantity visible", state.secondIssue.original_quantity, "3");
        equal("Second issue original unit visible", state.secondIssue.original_unit, "kg");
        const lot = await readLot();
        equal("5.2 minus 2.1 minus 3 exact quantity", lot.remaining_quantity_kg, "0.1");
        equal("Residual exact cost", lot.remaining_cost, "1.00");
      });
      await group("overdraw_rejection", async () => {
        const error = await expectApiError("Overdraw", () => mutate(owner, "overdraw", base + "/feed-issues", issuePayload({
          lot_id: state.lot.id, animal_id: state.animals[0].id, quantity: "0.2", unit: "kg",
          occurred_at: time(1), note: "Synthetic rejected overdraft",
        })), 409);
        equal("Overdraw error code", error.code, "INSUFFICIENT_STOCK");
        equal("Rejected overdraw adds no issue", (await owner.api.request(base + "/feed-issues")).items.length, 2);
        const lot = await readLot();
        equal("Rejected overdraw preserves quantity", lot.remaining_quantity_kg, "0.1");
        equal("Rejected overdraw preserves cost", lot.remaining_cost, "1.00");
      });
      await group("void_original_exact_reversal", async () => {
        const voided = await mutate(owner, "void-first-issue", base + `/feed-issues/${state.firstIssue.id}/void`,
          voidPayload({ expected_version: String(state.firstIssue.version), reason: "Synthetic explicit correction" }), 200);
        equal("Original quantity preserved on void", voided.quantity_kg, "2.1");
        equal("Original cost preserved on void", voided.cost, "21.00");
        equal("Void retains original input quantity", voided.original_quantity, "2.1");
        equal("Void retains original input unit", voided.original_unit, "kg");
        equal("Voided state/version", { state: voided.state, version: voided.version }, { state: "voided", version: 2 });
        equal("Void reason visible", voided.void_reason, "Synthetic explicit correction");
        equal("Void actor visible", voided.voided_by, accounts.owner.actor_id);
        check("Void timestamp visible and parseable", typeof voided.voided_at === "string" && !Number.isNaN(Date.parse(voided.voided_at)));
        state.currentLot = await readLot();
        equal("Reversal restores original 2.1 kg", state.currentLot.remaining_quantity_kg, "2.2");
        equal("Reversal restores original cost", state.currentLot.remaining_cost, "22.00");
        state.currentIssues = (await owner.api.request(base + "/feed-issues")).items;
        equal("Both original issue records remain", state.currentIssues.length, 2);
        equal("Active issue remains active", state.currentIssues.find(item => item.id === state.secondIssue.id)?.state, "active");
        state.summary = await owner.api.request(base + "/cost-summary");
        equal("Acquisition and expense remain separate", state.summary,
          { by_currency: [{ currency: "SAR", acquisition_cost: "52.00", feed_expense: "30.00" }] });
      });
      await group("viewer_denial", async () => {
        const viewer = clients.viewer;
        await login(viewer);
        equal("Viewer can read animals", (await viewer.api.request(base + "/animals")).items.length, 3);
        await expectApiError("Viewer cannot add an animal", () => mutate(viewer, "viewer-animal", base + "/animals",
          animalPayload({ tag: "SYNTHETIC-REJECTED-VIEWER", species: "goat", sex: "unknown", birth_mode: "unknown" })), 403);
        await expectApiError("Viewer cannot issue stock", () => mutate(viewer, "viewer-issue", base + "/feed-issues",
          issuePayload({ lot_id: state.lot.id, animal_id: state.animals[0].id, quantity: "1", unit: "kg", occurred_at: time(1), note: "" })), 403);
        equal("Viewer writes leave stock unchanged", (await readLot()).remaining_quantity_kg, "2.2");
        await logout(viewer);
      });
      await group("other_farm_and_tenant_denial", async () => {
        const other = clients.other;
        const otherBase = `/api/farms/${accounts.other.farm_id}`;
        await expectApiError("Owner cannot read other farm", () => owner.api.request(otherBase + "/animals"), 403);
        await login(other);
        equal("Other tenant's own animals empty", (await other.api.request(otherBase + "/animals")).items, []);
        equal("Other tenant's own lots empty", (await other.api.request(otherBase + "/feed-lots")).items, []);
        equal("Other tenant's own summary empty", await other.api.request(otherBase + "/cost-summary"), { by_currency: [] });
        await expectApiError("Other tenant cannot read owner farm", () => other.api.request(base + "/feed-lots"), 403);
        await expectApiError("Foreign animal unavailable in other scope", () => other.api.request(otherBase + `/animals/${state.animals[0].id}`), 404);
        await expectApiError("Foreign issue cannot be voided in other scope", () => mutate(other, "cross-scope-void",
          otherBase + `/feed-issues/${state.secondIssue.id}/void`, voidPayload({ expected_version: "1", reason: "Synthetic rejected cross-scope reversal" }), 200), 404);
        equal("Cross-scope attempts leave original stock unchanged", (await readLot()).remaining_quantity_kg, "2.2");
        await logout(other);
      });
      await group("production_logout_revokes_session", async () => {
        await logout(owner);
        equal("No unresolved intents at successful finish", ledger.all().length, 0);
      });
      if (existsSync(config.snapshot_path)) throw new Error("Refusing to overwrite domain snapshot.");
      writeFileSync(config.snapshot_path, JSON.stringify({ farm_id: farm, animals: state.animals,
        weights: state.weights, lot: state.currentLot, issues: state.currentIssues, summary: state.summary }, null, 2) + "\n", { mode: 0o600 });
    } else {
      const snapshot = JSON.parse(readFileSync(config.snapshot_path, "utf8"));
      await group("owner_relogin", async () => {
        await expectApiError("Restart begins without cookie", () => owner.api.request("/api/session"), 401);
        await login(owner);
        equal("Original farm scope reused", farm, snapshot.farm_id);
      });
      await group("persisted_animals_and_weights", async () => {
        const animals = (await owner.api.request(base + "/animals")).items;
        equal("Original animal count persisted", animals.length, snapshot.animals.length);
        for (const animal of snapshot.animals) {
          equal(`${animal.species} original profile persisted`, await owner.api.request(base + `/animals/${animal.id}`), animal);
        }
        for (const expected of snapshot.weights) {
          equal("Original weight IDs and values persisted", (await owner.api.request(base + `/animals/${expected.animal_id}/weights`)).items, expected.items);
        }
      });
      await group("persisted_stock_issues_summary", async () => {
        equal("Original lot ID and exact balance persisted", await readLot(), snapshot.lot);
        equal("Original active/voided issue records persisted", (await owner.api.request(base + "/feed-issues")).items, snapshot.issues);
        equal("Original acquisition and expense totals persisted", await owner.api.request(base + "/cost-summary"), snapshot.summary);
        equal("Expected final quantity", snapshot.lot.remaining_quantity_kg, "2.2");
        equal("Expected final expense", snapshot.summary.by_currency[0].feed_expense, "30.00");
      });
      await group("production_logout_revokes_session", async () => { await logout(owner); });
    }
    result.status = "passed";
  } catch (error) {
    result.status = "failed";
    result.error = { type: error.name, message: redact(error.message) };
    process.exitCode = 1;
  } finally {
    result.completed_at = new Date().toISOString();
    result.executed_assertions = result.groups.reduce((sum, item) => sum + item.assertions.length, 0);
    result.expected_groups = GROUPS[config.phase].map(name => `native.${config.phase}.${name}`);
    result.catalog_matches_execution = JSON.stringify(result.groups.map(item => item.id)) === JSON.stringify(result.expected_groups);
    if (!result.catalog_matches_execution) result.status = "failed";
    if (result.status !== "passed") process.exitCode = 1;
    save();
    console.log(JSON.stringify({ runner: result.runner, phase: result.phase, status: result.status,
      executed_groups: result.groups.length, executed_assertions: result.executed_assertions }));
  }
}

import { ApiClient, ApiError, UncertainResultError, friendlyError } from "./api.mjs";
import { IntentLedger, IntentConflictError, EpochGuard } from "./intent.mjs";
import { InputError } from "./serialization.mjs";
import { $, $$, element, button, birthText, speciesNames, sexNames, roleNames, timezoneName } from "./ui.mjs";
import { Forms } from "./forms.mjs";
import { renderAnimals, renderProfile, renderLots, renderIssues, renderCosts, renderPending } from "./views.mjs";

const api = new ApiClient();
const ledger = new IntentLedger();
const farmGuard = new EpochGuard();
const weightGuard = new EpochGuard();
const resource = () => ({ status: "loading", items: [], error: null });
const state = {
  session: null, serial: 0, farmId: null, page: "herd", selectedId: null,
  saving: false, authBusy: false, refreshing: false, species: "all", query: "",
  animals: resource(), lots: resource(), issues: resource(), costs: resource(), weights: resource(),
};
let farmAbort;
let weightAbort;
let mutationAbort;
let loginNotice = "";
const forms = new Forms(submitForm);
const scope = () => `${state.serial}:${state.farmId}`;
const sessionPrefix = () => `${state.serial}:`;
const farm = () => state.session?.farms.find(item => item.id === state.farmId);
const canWrite = () => ["owner", "manager", "operator"].includes(farm()?.role);
const farmPath = () => `/api/farms/${encodeURIComponent(state.farmId)}`;
const selectedAnimal = () => state.animals.items.find(animal => animal.id === state.selectedId);
const hasRetired = () => ledger.all().some(entry => entry.retired);

function notify(message, tone = "") {
  const node = $("#app-notice");
  node.textContent = message;
  node.className = `notice ${tone ? `notice-${tone}` : ""}`;
  node.setAttribute("role", tone === "error" ? "alert" : "status");
  node.hidden = !message;
}

function acknowledgeRetired() {
  if (state.saving) return;
  if (!window.confirm("إزالة هذا التذكير لا تُبطل أي عملية قد تكون حُفظت. تحقّق من السجلات السابقة قبل إدخال الطلب من جديد. هل تريد إزالة التذكير؟")) return;
  ledger.clearRetired(); renderLoginNotice(); render();
}

function renderLoginNotice() {
  const node = $("#login-notice");
  node.replaceChildren();
  if (loginNotice) node.append(element("p", "", loginNotice));
  if (hasRetired()) {
    node.append(element("p", "", "هناك طلبات من جلسة سابقة لم يصل تأكيدها. لا يمكن إعادة محاولتها بعد تغير الجلسة. تحقّق من سجلات المزرعة قبل إدخالها مجددًا."), button("فهمت؛ إزالة التذكير", acknowledgeRetired, "secondary", state.saving));
  }
  node.hidden = !loginNotice && !hasRetired();
}

function resetResources() {
  for (const name of ["animals", "lots", "issues", "costs", "weights"]) state[name] = resource();
  state.selectedId = null; state.refreshing = false;
}

function invalidateContext() {
  farmGuard.advance(); weightGuard.advance(); farmAbort?.abort(); weightAbort?.abort();
  mutationAbort?.abort();
  forms.closeAll();
}

function removeSession(message, { discard = false } = {}) {
  const prefix = sessionPrefix();
  if (discard) ledger.clearSession(prefix); else ledger.retireSession(prefix);
  invalidateContext(); state.serial += 1; state.session = null; state.farmId = null;
  resetResources(); state.authBusy = false;
  $("#password").value = ""; $("#user-name").textContent = ""; $("#farm-select").replaceChildren();
  for (const target of ["animal-list", "profile-facts", "weight-list", "lot-list", "issue-list", "cost-list", "pending-list"]) $(`#${target}`).replaceChildren();
  $("#animal-profile").hidden = true;
  loginNotice = message; renderLoginNotice(); render();
}

function validSession(session) {
  return session && typeof session.csrf_token === "string" && session.csrf_token.length > 0 && session.user && Array.isArray(session.farms) && session.farms.every(item => typeof item.id === "string" && typeof item.name === "string" && typeof item.role === "string");
}

async function establishSession(session) {
  if (!validSession(session)) throw new ApiError(502, "invalid_response", "Invalid session response");
  ledger.retireSession(sessionPrefix());
  invalidateContext(); state.serial += 1; state.session = session;
  state.farmId = session.farms[0]?.id || null;
  state.page = "herd"; state.species = "all"; state.query = "";
  $("#species-filter").value = "all"; $("#tag-search").value = "";
  resetResources(); loginNotice = "";
  $("#login-error").hidden = true; $("#password").value = "";
  $("#user-name").textContent = session.user.display_name || session.user.username || "الحساب الحالي";
  $("#farm-select").replaceChildren(...session.farms.map(item => {
    const option = element("option", "", item.name); option.value = item.id; return option;
  }));
  notify(""); render();
  if (state.farmId) await refreshFarm();
}

function renderControls() {
  const busy = state.saving || state.authBusy;
  $("#farm-select").disabled = busy || !state.session?.farms.length;
  for (const option of $("#farm-select").options) {
    const entry = state.session.farms.find(item => item.id === option.value);
    const count = ledger.list(`${state.serial}:${option.value}`).filter(item => item.state === "uncertain" || item.retrying).length;
    if (entry) option.textContent = `${entry.name}${count ? ` · طلبات غير مؤكدة: ${count}` : ""}`;
  }
  $("#logout").disabled = busy;
  $("#farm-role").textContent = roleNames[farm()?.role] || "عرض فقط";
  $$('[data-refresh]').forEach(control => { control.disabled = busy || state.refreshing; });
  $$('[data-write]').forEach(control => { control.hidden = !canWrite(); });
  $("#open-animal").disabled = busy || state.animals.status !== "ready" || !!ledger.get(scope(), "animal");
  $("#open-weight").disabled = busy || !selectedAnimal() || state.weights.status !== "ready" || !!ledger.get(scope(), `weight:${state.selectedId}`);
  $("#open-lot").disabled = busy || !!ledger.get(scope(), "lot");
  $("#open-issue").disabled = busy || state.animals.status !== "ready" || state.lots.status !== "ready" || !state.animals.items.length || !state.lots.items.some(lot => !/^0+(?:\.0+)?$/.test(lot.remaining_quantity_kg)) || !!ledger.get(scope(), "issue");
  $("#species-filter").disabled = state.animals.status !== "ready";
  $("#tag-search").disabled = state.animals.status !== "ready";
  $("#mutation-progress").hidden = !state.saving;
  $("#retired-notice").hidden = !hasRetired();
  $("#acknowledge-retired").disabled = busy;
}

function render() {
  $("#boot-panel").hidden = true;
  $("#app-shell").hidden = !state.session;
  $("#login-panel").hidden = !!state.session;
  $(".skip-link").href = state.session ? "#workspace-main" : "#login-title";
  if (!state.session) {
    $("#login-fields").disabled = state.authBusy || state.saving;
    $("#login-submit").disabled = state.authBusy || state.saving;
    $("#login-submit").textContent = state.saving ? "جارٍ إنهاء متابعة الجلسة السابقة…" : state.authBusy ? "جارٍ تسجيل الدخول…" : "الدخول إلى المزرعة";
    renderLoginNotice();
    return;
  }
  $("#no-farms").hidden = !!state.farmId;
  $$("[data-page]").forEach(control => {
    const active = control.dataset.page === state.page;
    control.classList.toggle("active", active); control.disabled = !state.farmId || state.authBusy;
    if (active) control.setAttribute("aria-current", "page"); else control.removeAttribute("aria-current");
  });
  for (const page of ["herd", "feeds", "costs"]) $(`#page-${page}`).hidden = !state.farmId || state.page !== page;
  renderControls();
  if (!state.farmId) return;
  renderAnimals(state.animals, { species: state.species, query: state.query, selectedId: state.selectedId, onSelect: selectAnimal, onRefresh: refreshFarm, onReset: resetFilters });
  renderProfile(selectedAnimal(), state.animals.items, state.weights, { onRefresh: refreshWeights });
  renderLots(state.lots, { canWrite: canWrite(), busy: state.saving || state.authBusy, onIssue: openIssue, onRefresh: refreshFarm, issueBlocked: $("#open-issue").disabled });
  renderIssues(state.issues, state.animals.items, state.lots.items, { canWrite: canWrite(), busy: state.saving || state.authBusy, onVoid: openVoid, onRefresh: refreshFarm, voidBlocked: id => !!ledger.get(scope(), `void:${id}`) });
  renderCosts(state.costs, refreshFarm);
  renderPending(ledger.list(scope()).filter(entry => entry.state === "uncertain" || entry.retrying), { busy: state.saving || state.authBusy, onRetry: retryIntent, onCancel: cancelIntent });
}

function listResource(result, property = "items") {
  if (result.status === "rejected") return { status: "error", items: [], error: result.reason };
  if (!Array.isArray(result.value?.[property])) return { status: "error", items: [], error: new ApiError(502, "invalid_response", "Invalid list response") };
  return { status: "ready", items: result.value[property], error: null };
}

async function refreshFarm() {
  if (!state.session || !state.farmId || state.saving) return;
  const ticket = farmGuard.advance();
  farmAbort?.abort(); weightAbort?.abort(); weightGuard.advance();
  farmAbort = new AbortController(); const signal = farmAbort.signal;
  state.refreshing = true;
  for (const name of ["animals", "lots", "issues", "costs", "weights"]) state[name] = resource();
  render();
  const base = farmPath();
  const results = await Promise.allSettled([
    api.request(`${base}/animals`, { signal }), api.request(`${base}/feed-lots`, { signal }),
    api.request(`${base}/feed-issues`, { signal }), api.request(`${base}/cost-summary`, { signal }),
  ]);
  if (!farmGuard.current(ticket)) return;
  if (results.some(result => result.status === "rejected" && result.reason instanceof ApiError && result.reason.status === 401)) {
    removeSession("انتهت الجلسة. سجّل الدخول مجددًا للمتابعة."); return;
  }
  [state.animals, state.lots, state.issues, state.costs] = results.map((result, index) => listResource(result, index === 3 ? "by_currency" : "items"));
  state.refreshing = false;
  if (!selectedAnimal()) state.selectedId = null;
  render();
  if (state.selectedId) await refreshWeights();
}

async function refreshWeights() {
  if (!state.session || !state.farmId || !state.selectedId) return;
  const ticket = weightGuard.advance(); const farmTicket = farmGuard.capture();
  const id = state.selectedId; weightAbort?.abort(); weightAbort = new AbortController();
  state.weights = resource(); render();
  try {
    const result = await api.request(`${farmPath()}/animals/${encodeURIComponent(id)}/weights`, { signal: weightAbort.signal });
    if (!weightGuard.current(ticket) || !farmGuard.current(farmTicket) || id !== state.selectedId) return;
    state.weights = listResource({ status: "fulfilled", value: result });
  } catch (error) {
    if (!weightGuard.current(ticket) || !farmGuard.current(farmTicket) || id !== state.selectedId) return;
    if (error instanceof ApiError && error.status === 401) { removeSession("انتهت الجلسة. سجّل الدخول مجددًا للمتابعة."); return; }
    state.weights = { status: "error", items: [], error };
  }
  render();
}

async function selectAnimal(id) {
  if (!state.animals.items.some(animal => animal.id === id)) return;
  state.selectedId = id; state.weights = resource(); render();
  const title = $("#profile-title"); title.tabIndex = -1; title.focus({ preventScroll: true });
  $("#animal-profile").scrollIntoView({ behavior: "auto", block: "start" });
  await refreshWeights();
}

function resetFilters() {
  state.species = "all"; state.query = ""; $("#species-filter").value = "all"; $("#tag-search").value = ""; render();
}

function openAllowed(slot) {
  if (!canWrite() || state.saving || state.authBusy) return false;
  if (ledger.get(scope(), slot)) {
    notify("هناك طلب سابق لهذا الإجراء ينتظر التأكيد. أعد محاولته أو أنهِ متابعته قبل إدخال طلب آخر.", "warning");
    $("#pending-requests").scrollIntoView({ block: "start" }); return false;
  }
  return true;
}

function openIssue(lotId) {
  if (!openAllowed("issue") || $("#open-issue").disabled) return;
  forms.open("issue", { scope: scope() }, { animals: state.animals.items, lots: state.lots.items, lotId });
}

function openVoid(id) {
  const issue = state.issues.items.find(item => item.id === id);
  if (!issue || issue.state !== "active" || !openAllowed(`void:${id}`)) return;
  forms.open("void", { scope: scope(), issueId: id }, { issue, animals: state.animals.items, lots: state.lots.items });
}

function describe(kind, payload, context) {
  const base = farmPath();
  const tag = id => state.animals.items.find(animal => animal.id === id)?.tag || "حيوان غير متاح";
  const lot = id => state.lots.items.find(entry => entry.id === id)?.name || "دفعة غير متاحة";
  const unit = payload.unit === "g" ? "غرام" : "كيلوغرام";
  const prefix = [["المزرعة", farm().name]];
  if (kind === "animal") return { slot: kind, path: `${base}/animals`, label: `تسجيل الحيوان ${payload.tag}`, summary: [...prefix, ["الوسم", payload.tag], ["النوع", speciesNames[payload.species]], ["الجنس", sexNames[payload.sex]], ["السلالة", payload.breed || "غير مسجّلة"], ["العمر", birthText(payload.birth)], ...(payload.birth.mode === "estimated" ? [["مصدر التقدير", payload.birth.source]] : []), ["الأم", payload.dam_id ? tag(payload.dam_id) : "غير مسجّلة"], ["الأب", payload.sire_id ? tag(payload.sire_id) : "غير مسجّل"]] };
  if (kind === "weight") return { slot: `weight:${context.animalId}`, path: `${base}/animals/${encodeURIComponent(context.animalId)}/weights`, label: `تسجيل وزن الحيوان ${tag(context.animalId)}`, summary: [...prefix, ["الحيوان", tag(context.animalId)], ["الوزن الأصلي", `${payload.quantity} ${unit}`], ["وقت القياس", payload.observed_at], ["الطريقة", payload.method], ["المصدر", payload.source]] };
  if (kind === "lot") return { slot: kind, path: `${base}/feed-lots`, label: `استلام دفعة ${payload.name}`, summary: [...prefix, ["الدفعة", payload.name], ["الكمية", `${payload.quantity} ${unit}`], ["التكلفة", `${payload.total_cost} ${payload.currency}`], ["وقت الاستلام", payload.received_at]] };
  if (kind === "issue") return { slot: kind, path: `${base}/feed-issues`, label: `صرف علف للحيوان ${tag(payload.animal_id)}`, summary: [...prefix, ["الحيوان", tag(payload.animal_id)], ["الدفعة", lot(payload.lot_id)], ["الكمية", `${payload.quantity} ${unit}`], ["وقت الصرف", payload.occurred_at], ["الملاحظة", payload.note || "غير مسجّلة"]] };
  if (kind === "void") {
    const issue = state.issues.items.find(item => item.id === context.issueId);
    return { slot: `void:${context.issueId}`, path: `${base}/feed-issues/${encodeURIComponent(context.issueId)}/void`, label: `إبطال صرف علف للحيوان ${tag(issue?.animal_id)}`, summary: [...prefix, ["الحيوان", tag(issue?.animal_id)], ["الدفعة", lot(issue?.lot_id)], ["إصدار السجل", payload.expected_version], ["سبب الإبطال", payload.reason]] };
  }
  throw new InputError("", "هذا الإجراء غير متاح.");
}

async function submitForm(kind, payload, context) {
  if (!context || context.scope !== scope() || !state.session || !canWrite()) throw new InputError("", "تغيّرت الجلسة أو المزرعة. أغلق النافذة وافتح الإجراء مجددًا.");
  if (state.saving || state.authBusy) return;
  const description = describe(kind, payload, context);
  let intent;
  try { intent = ledger.prepare(scope(), description.slot, description.path, payload, description.label, description.summary); }
  catch (error) {
    if (error instanceof IntentConflictError) throw new InputError("", "هناك محاولة سابقة غير محسومة لهذا الإجراء. تابعها من قائمة الطلبات التي تحتاج إلى تأكيد.");
    throw error;
  }
  await sendIntent(intent, kind);
}

async function sendIntent(intent, formKind = null) {
  if (!state.session || intent.scope !== scope() || state.saving || state.authBusy) return;
  ledger.start(intent, scope()); state.saving = true; forms.setBusy(true); render();
  const controller = new AbortController(); mutationAbort = controller;
  const timeout = setTimeout(() => controller.abort(), 30000);
  let succeeded = false;
  try {
    const result = await api.request(intent.path, { method: "POST", body: intent.body, csrf: state.session.csrf_token, key: intent.key, mutation: true, signal: controller.signal });
    if (typeof result?.id !== "string") throw new UncertainResultError(new Error("Missing receipt identifier"));
    ledger.complete(intent); succeeded = true;
    if (intent.scope === scope()) {
      if (formKind) forms.close(formKind);
      notify(`تم تأكيد ${intent.label}.`, "success");
      if (intent.slot === "animal") { state.selectedId = result.id; state.page = "herd"; }
    }
  } catch (error) {
    if (error instanceof UncertainResultError) ledger.uncertain(intent); else ledger.reject(intent);
    if (intent.scope === scope()) {
      if (error instanceof ApiError && error.status === 401) {
        if (formKind) forms.close(formKind);
        removeSession("انتهت الجلسة. سجّل الدخول مجددًا للمتابعة.");
      } else if (ledger.get(intent.scope, intent.slot)) {
        if (formKind) forms.close(formKind);
        notify(error instanceof UncertainResultError ? friendlyError(error) : `لم يمكن تأكيد الطلب السابق. ${friendlyError(error)} احتفظنا ببيانات المحاولة الأصلية.`, "warning");
      } else if (formKind) forms.error(formKind, error);
      else notify(friendlyError(error), "error");
    }
  } finally {
    clearTimeout(timeout);
    if (mutationAbort === controller) { mutationAbort = null; state.saving = false; forms.setBusy(false); }
    render();
  }
  if (succeeded && intent.scope === scope()) await refreshFarm();
  else if (intent.scope === scope() && ledger.get(intent.scope, intent.slot)) {
    $("#pending-title").tabIndex = -1; $("#pending-title").focus();
  }
}

async function retryIntent(intent) { await sendIntent(intent); }

function cancelIntent(intent) {
  if (state.saving || intent.scope !== scope()) return;
  if (!window.confirm("قد يكون هذا الطلب قد حُفظ بالفعل. إنهاء المتابعة لا يُبطل أي عملية حُفظت، وإدخالها من جديد قد يكرّرها. تحقّق من السجلات أولًا. هل تريد إنهاء متابعة هذا الطلب؟")) return;
  ledger.cancel(intent); notify("أُنهيت متابعة الطلب دون إبطال أي عملية قد تكون حُفظت. تحقّق من السجلات قبل إدخاله مجددًا.", "warning"); render();
}

async function logout() {
  if (!state.session || state.saving || state.authBusy) return;
  const unresolved = ledger.all().filter(entry => entry.intent.scope.startsWith(sessionPrefix()) && !entry.retired);
  if (unresolved.length && !window.confirm("هناك طلبات لم يصل تأكيدها. تسجيل الخروج ينهي متابعتها في هذه الجلسة، ولا يُبطل أي عملية قد تكون حُفظت. تحقّق من السجلات قبل إدخالها مجددًا. هل تريد تسجيل الخروج؟")) return;
  state.authBusy = true; render();
  try {
    await api.logout(state.session.csrf_token);
    removeSession("تم تسجيل الخروج.", { discard: true });
  } catch (error) {
    let signedOut = error instanceof ApiError && error.status === 401;
    if (!signedOut) {
      try { await api.request("/api/session"); }
      catch (checkError) { signedOut = checkError instanceof ApiError && checkError.status === 401; }
    }
    if (signedOut) removeSession("تم تسجيل الخروج.", { discard: true });
    else notify("لم يمكن تأكيد تسجيل الخروج. أعد المحاولة حتى يظهر تأكيد الخروج.", "error");
  } finally { state.authBusy = false; render(); }
}

$("#login-form").addEventListener("submit", async event => {
  event.preventDefault(); if (state.authBusy || state.saving) return;
  state.authBusy = true; $("#login-fields").disabled = true; $("#login-submit").disabled = true;
  $("#login-submit").textContent = "جارٍ تسجيل الدخول…"; $("#login-error").hidden = true;
  const payload = { username: $("#username").value.trim(), password: $("#password").value };
  try {
    await api.request("/api/login", { method: "POST", body: JSON.stringify(payload) });
    await establishSession(await api.request("/api/session"));
  } catch (error) {
    $("#login-error").textContent = friendlyError(error, { login: true }); $("#login-error").hidden = false;
    // Login may have set an HttpOnly cookie before a response was lost. A read safely reconciles it.
    if (!(error instanceof ApiError) || error.status >= 500) {
      try { await establishSession(await api.request("/api/session")); } catch { /* The login error remains visible. */ }
    }
  } finally {
    $("#password").value = ""; state.authBusy = false;
    $("#login-fields").disabled = false; $("#login-submit").disabled = false; $("#login-submit").textContent = "الدخول إلى المزرعة"; render();
  }
});

$("#farm-select").addEventListener("change", async event => {
  const next = event.target.value;
  if (state.saving || state.authBusy || !state.session?.farms.some(item => item.id === next)) { event.target.value = state.farmId || ""; return; }
  invalidateContext(); state.farmId = next; resetResources(); resetFilters(); notify("");
  await refreshFarm();
});
$("#logout").addEventListener("click", logout);
$("#acknowledge-retired").addEventListener("click", acknowledgeRetired);
$$('[data-page]').forEach(control => control.addEventListener("click", () => {
  state.page = control.dataset.page; render();
  const title = $(`#${state.page}-title`); title.tabIndex = -1; title.focus({ preventScroll: true });
}));
$$('[data-refresh]').forEach(control => control.addEventListener("click", refreshFarm));
$("#species-filter").addEventListener("change", event => { state.species = event.target.value; render(); });
$("#tag-search").addEventListener("input", event => { state.query = event.target.value; render(); });
$("#close-profile").addEventListener("click", () => { weightGuard.advance(); weightAbort?.abort(); state.selectedId = null; state.weights = resource(); render(); $("#animal-list-title").tabIndex = -1; $("#animal-list-title").focus(); });
$("#open-animal").addEventListener("click", () => { if (openAllowed("animal") && !$("#open-animal").disabled) forms.open("animal", { scope: scope() }, { animals: state.animals.items }); });
$("#open-weight").addEventListener("click", () => { const animal = selectedAnimal(); if (animal && openAllowed(`weight:${animal.id}`) && !$("#open-weight").disabled) forms.open("weight", { scope: scope(), animalId: animal.id }, { animal }); });
$("#open-lot").addEventListener("click", () => { if (openAllowed("lot")) forms.open("lot", { scope: scope() }); });
$("#open-issue").addEventListener("click", () => openIssue());
$("#timezone-label").textContent = timezoneName();
window.addEventListener("beforeunload", event => {
  if (ledger.hasPending()) { event.preventDefault(); event.returnValue = ""; }
});

try { await establishSession(await api.request("/api/session")); }
catch (error) {
  if (error instanceof ApiError && error.status === 401) loginNotice = "";
  else loginNotice = "تعذر التحقق من الجلسة الحالية. يمكنك محاولة تسجيل الدخول عند توفر الاتصال.";
  renderLoginNotice(); render();
}

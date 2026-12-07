import { ApiClient, ApiError, UncertainResultError, friendlyError,validReceipt } from "./api.mjs";
import { IntentConflictError, EpochGuard } from "./intent.mjs";
import {DurableIntentLedger,durableScope} from './offline.mjs';
import {ReadVault} from './read-vault.mjs';
import {readAllowed,liveAuthorityRead} from './read-policy.mjs';
import {DomainWorkbench,domainPages} from './workbench.mjs';
import { InputError } from "./serialization.mjs";
import { $, $$, element, button, birthText, speciesNames, sexNames, roleNames, timezoneName } from "./ui.mjs";
import { Forms } from "./forms.mjs";
import { renderAnimals, renderProfile, renderLots, renderIssues, renderCosts, renderPending } from "./views.mjs";

const api = new ApiClient();
const vault=new ReadVault();
const ledger = new DurableIntentLedger({onChange:()=>{if(state.session)render();}});
const farmGuard = new EpochGuard();
const weightGuard = new EpochGuard();
const resource = () => ({ status: "loading", items: [], error: null });
const state = {
  session: null, serial: 0, farmId: null, page: "herd", selectedId: null,
  saving: false, authBusy: false, refreshing: false, species: "all", query: "",
  storageReady:false,offlineMode:false,readData:{},verifiedAt:null,
  animals: resource(), lots: resource(), issues: resource(), costs: resource(), weights: resource(),
};
let farmAbort;
let weightAbort;
let mutationAbort;
let loginNotice = "";
let authEpoch=0;
const authChannel=typeof BroadcastChannel==='function'?new BroadcastChannel('livestock-auth-v6'):null;
const forms = new Forms(submitForm);
const scope = () => state.session&&state.farmId?durableScope(state.session.user,state.farmId):null;
const farm = () => state.session?.farms.find(item => item.id === state.farmId);
const canWrite = (permission='herd.write') => Array.isArray(farm()?.permissions)?farm().permissions.includes(permission):["owner", "manager", "operator"].includes(farm()?.role);
const farmPath = () => `/api/farms/${encodeURIComponent(state.farmId)}`;
const selectedAnimal = () => state.animals.items.find(animal => animal.id === state.selectedId);
const hasRetired = () => ledger.all().some(entry => entry.intent.scope!==scope());
const workbench=new DomainWorkbench({context:()=>({scope:scope(),api,base:farmPath(),farmName:farm()?.name,
  animals:state.animals.items,busy:state.saving||state.authBusy||state.refreshing,can:canWrite,storageReady:state.storageReady,
  offline:state.offlineMode,cached:cachedRead,onRead:rememberRead}),onSubmit:submitDomain,notify});

function readSnapshot(){
  const user=state.session.user;
  return {verifiedUser:{id:user.id,tenant_id:user.tenant_id,username:user.username,...(user.display_name?{display_name:user.display_name}:{})},
    farms:state.session.farms.map(({id,name,role,permissions})=>({id,name,role,...(permissions?{permissions:[...permissions]}:{})})),
    verified_at:state.verifiedAt,farmData:structuredClone(state.readData)};
}
function cachedRead(suffix){
  if(liveAuthorityRead(suffix))throw new InputError('','تتطلب هذه القراءة اتصالًا للتحقق من صلاحية المستخدم والمصدر الحالي.');
  const saved=state.readData[state.farmId]?.collections;
  if(!saved||!Object.hasOwn(saved,suffix))throw new InputError('','لم تُحفظ هذه القراءة في النسخة المحلية. افتح السجل أثناء الاتصال ثم حدّث النسخة.');
  if(!readAllowed(suffix,saved[suffix],canWrite))throw new InputError('','لا تسمح الصلاحيات المتحققة لهذا الحساب بقراءة هذا السجل المحفوظ.');
  const result=structuredClone(saved[suffix]);
  if(suffix.split('?')[0]==='/map')for(const point of result.items||[]){
    if(point.observed_at&&Number.isFinite(Date.parse(point.observed_at))){point.age_seconds=Math.max(0,Math.floor((Date.now()-Date.parse(point.observed_at))/1000));point.status=point.age_seconds>point.stale_after_seconds?'stale':'recent';}
  }
  return result;
}
function carryVerifiedReads(previous){
  const user=state.session.user;
  if(previous.verifiedUser.id!==user.id||previous.verifiedUser.tenant_id!==user.tenant_id)throw new InputError('','النسخة تخص هوية أخرى؛ لا يمكن ربطها بهذا الحساب.');
  for(const currentFarm of state.session.farms){
    const old=previous.farmData[currentFarm.id];if(!old)continue;
    const permits=permission=>currentFarm.permissions?.includes(permission);
    const data={};
    for(const [suffix,value] of Object.entries(old.collections||{})){
      const path=suffix.split('?')[0];if(liveAuthorityRead(suffix))continue;
      const oldFarm=previous.farms.find(entry=>entry.id===currentFarm.id);
      if((path==='/supply/outbox'||/^\/material-lots\/[^/]+\/movements$/.test(path))&&JSON.stringify([...(oldFarm?.permissions||[])].sort())!==JSON.stringify([...(currentFarm.permissions||[])].sort()))continue;
      if(readAllowed(suffix,value,permits))(data.collections??={})[suffix]=value;
    }
    for(const [dataset,permission] of Object.entries({animals:'herd.read',groups:'herd.read',lots:'operations.read',issues:'operations.read',costs:'operations.read'})){
      if(permits(permission)&&Object.hasOwn(old,dataset))data[dataset]=old[dataset];
    }
    const fresh=state.readData[currentFarm.id]||{};
    state.readData[currentFarm.id]={...data,...fresh,collections:{...data.collections,...fresh.collections}};
  }
}
function rememberRead(suffix,value,owner=scope()){
  if(!state.session||state.offlineMode||owner!==scope()||!readAllowed(suffix,value,canWrite))return;
  const data=state.readData[state.farmId]??={};
  (data.collections??={})[suffix]=structuredClone(value);
  const dataset={'/animals':'animals','/feed-lots':'lots','/feed-issues':'issues','/cost-summary':'costs','/groups':'groups'}[suffix];
  if(dataset)data[dataset]=structuredClone(value[dataset==='costs'?'by_currency':'items']||[]);
  if(vault.unlocked){const captured=state.serial;vault.save(readSnapshot()).catch(error=>{
    if(captured===state.serial){vault.lock();notify(`لم تُحدّث النسخة المحلية: ${error.message}`,'warning');}
  });}
}

function notify(message, tone = "") {
  const node = $("#app-notice");
  node.textContent = message;
  node.className = `notice ${tone ? `notice-${tone}` : ""}`;
  node.setAttribute("role", tone === "error" ? "alert" : "status");
  node.hidden = !message;
}

function renderLoginNotice() {
  const node = $("#login-notice");
  node.replaceChildren();
  if (loginNotice) node.append(element("p", "", loginNotice));
  node.hidden = !loginNotice;
}

function resetResources() {
  for (const name of ["animals", "lots", "issues", "costs", "weights"]) state[name] = resource();
  state.selectedId = null; state.refreshing = false;
}

function invalidateContext() {
  farmGuard.advance(); weightGuard.advance(); farmAbort?.abort(); weightAbort?.abort();
  mutationAbort?.abort();
  forms.closeAll();workbench.invalidate();
  $('#vault-dialog').close();$('#vault-passphrase').value='';$('#vault-confirm').value='';
}

function removeSession(message) {
  vault.lock();state.offlineMode=false;state.readData={};state.verifiedAt=null;
  ledger.deactivate();state.storageReady=false;
  invalidateContext(); state.serial += 1; state.session = null; state.farmId = null;
  resetResources(); state.authBusy = false;
  $("#password").value = "";$('#offline-passphrase').value=''; $("#user-name").textContent = ""; $("#farm-select").replaceChildren();
  for (const target of ["animal-list", "profile-facts", "weight-list", "lot-list", "issue-list", "cost-list", "pending-list"]) $(`#${target}`).replaceChildren();
  $("#animal-profile").hidden = true;
  loginNotice = message; renderLoginNotice(); render();
}

async function reconcileAccount({broadcast=false}={}){
  const ticket=++authEpoch;
  if(broadcast){removeSession('جارٍ التحقق من الحساب بعد تغييره في تبويب آخر…');}
  else if(state.offlineMode)return;
  else if(state.session&&navigator.onLine){$('#app-shell').hidden=true;document.body.dataset.verifyingAccount='true';}
  else return;
  try{
    const current=await api.request('/api/session');if(ticket!==authEpoch)return;
    if(!state.session||current.user.id!==state.session.user.id||current.user.tenant_id!==state.session.user.tenant_id||JSON.stringify(current.farms)!==JSON.stringify(state.session.farms)){
      if(state.session)removeSession('');await establishSession(current);
    }else{
      state.session=current;await ledger.refresh();render();
    }
  }catch(error){
    if(ticket!==authEpoch)return;
    if(error instanceof ApiError&&error.status===401)removeSession('انتهت الجلسة. طلباتك محفوظة للحساب نفسه.');
    else if(state.session)removeSession('تعذر التحقق من الحساب الحالي. طلباتك محفوظة؛ أعد الدخول عند توفر الاتصال.');
  }finally{if(ticket===authEpoch)delete document.body.dataset.verifyingAccount;}
}
if(authChannel)authChannel.onmessage=event=>{if(event.data?.type==='changed')reconcileAccount({broadcast:true});};

function validSession(session) {
  return session && typeof session.csrf_token === "string" && session.csrf_token.length > 0 && typeof session.user?.id==='string' && typeof session.user?.tenant_id==='string' && Array.isArray(session.farms) && session.farms.every(item => typeof item.id === "string" && typeof item.name === "string" && typeof item.role === "string");
}

async function establishSession(session,{offlineSnapshot=null}={}) {
  if (!offlineSnapshot&&!validSession(session)) throw new ApiError(502, "invalid_response", "Invalid session response");
  if(!offlineSnapshot){
    vault.lock();
    const authority=await vault.noteVerifiedSession(session);
    if(authority.changed)authChannel?.postMessage({type:'changed'});
  }
  ledger.deactivate();
  invalidateContext(); state.serial += 1; state.session = session;
  state.offlineMode=!!offlineSnapshot;
  state.readData=offlineSnapshot?structuredClone(offlineSnapshot.farmData):{};
  state.verifiedAt=offlineSnapshot?.verified_at||new Date().toISOString();
  state.farmId = session.farms[0]?.id || null;
  state.page = session.farms[0]?.role==='collaborator'?'sharing':'herd'; state.species = "all"; state.query = "";
  $("#species-filter").value = "all"; $("#tag-search").value = "";
  resetResources(); loginNotice = "";
  $("#login-error").hidden = true; $("#password").value = "";
  $("#user-name").textContent = session.user.display_name || session.user.username || "الحساب الحالي";
  $("#farm-select").replaceChildren(...session.farms.map(item => {
    const option = element("option", "", item.name); option.value = item.id; return option;
  }));
  try{await ledger.activate(session.user);state.storageReady=true;notify('');}
  catch(error){state.storageReady=false;notify(friendlyError(error),'error');}
  render();
  if (state.farmId) await refreshFarm();
}

function renderControls() {
  const busy = state.saving || state.authBusy;
  $("#farm-select").disabled = busy || !state.session?.farms.length;
  for (const option of $("#farm-select").options) {
    const entry = state.session.farms.find(item => item.id === option.value);
    const count = ledger.list(durableScope(state.session.user,option.value)).length;
    if (entry) option.textContent = `${entry.name}${count ? ` · طلبات غير مؤكدة: ${count}` : ""}`;
  }
  $("#logout").disabled = busy;
  $('#logout').textContent=state.offlineMode?'قفل النسخة':'تسجيل الخروج';
  $('#open-vault').hidden=state.offlineMode;$('#open-vault').disabled=busy;
  $('#offline-mode-notice').hidden=!state.offlineMode;
  $('#offline-mode-text').textContent=state.offlineMode?`وضع النسخة المحلية؛ آخر تحقق من الحساب ${new Date(state.verifiedAt).toLocaleString('ar')}. البيانات والصلاحيات محفوظة سابقًا. تُحفظ الطلبات للمراجعة، ويلزم تسجيل الدخول قبل إرسالها.`:'';
  $("#farm-role").textContent = roleNames[farm()?.role] || "عرض فقط";
  $$('[data-refresh]').forEach(control => { control.disabled = busy || state.refreshing; });
  $$('[data-write]').forEach(control => { control.hidden = !canWrite(['open-lot','open-issue'].includes(control.id)?'operations.write':'herd.write'); });
  $("#open-animal").disabled = busy || state.animals.status !== "ready" || !!ledger.get(scope(), "animal");
  $("#open-weight").disabled = busy || !selectedAnimal() || state.weights.status !== "ready" || !!ledger.get(scope(), `weight:${state.selectedId}`);
  $("#open-lot").disabled = busy || !!ledger.get(scope(), "lot");
  $("#open-issue").disabled = busy || state.animals.status !== "ready" || state.lots.status !== "ready" || !state.animals.items.length || !state.lots.items.some(lot => !/^0+(?:\.0+)?$/.test(lot.remaining_quantity_kg)) || !!ledger.get(scope(), "issue");
  $("#species-filter").disabled = state.animals.status !== "ready";
  $("#tag-search").disabled = state.animals.status !== "ready";
  $("#mutation-progress").hidden = !state.saving;
  $("#retired-notice").hidden = !hasRetired();
  if(!state.storageReady)$$('[data-write]').forEach(control=>{control.disabled=true;});
}

function render() {
  $("#boot-panel").hidden = true;
  $("#app-shell").hidden = !state.session;
  $("#login-panel").hidden = !!state.session;
  $(".skip-link").href = state.session ? "#workspace-main" : "#login-title";
  if (!state.session) {
    for(const page of Object.keys(domainPages))$(`#page-${page}`).hidden=true;
    $("#login-fields").disabled = state.authBusy || state.saving;
    $('#offline-unlock-fields').disabled=state.authBusy||state.saving;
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
  for(const name of ['herd','feeds','costs'])document.querySelector(`[data-page="${name}"]`).hidden=!canWrite(name==='herd'?'herd.read':'operations.read');
  for (const page of ["herd", "feeds", "costs"]) $(`#page-${page}`).hidden = !state.farmId || state.page !== page;
  workbench.render(state.page);
  renderControls();
  if (!state.farmId) return;
  renderAnimals(state.animals, { species: state.species, query: state.query, selectedId: state.selectedId, onSelect: selectAnimal, onRefresh: refreshFarm, onReset: resetFilters });
  renderProfile(selectedAnimal(), state.animals.items, state.weights, { onRefresh: refreshWeights });
  renderLots(state.lots, { canWrite: canWrite('operations.write'), busy: state.saving || state.authBusy, onIssue: openIssue, onRefresh: refreshFarm, issueBlocked: $("#open-issue").disabled });
  renderIssues(state.issues, state.animals.items, state.lots.items, { canWrite: canWrite('operations.write'), busy: state.saving || state.authBusy, onVoid: openVoid, onRefresh: refreshFarm, voidBlocked: id => !!ledger.get(scope(), `void:${id}`) });
  renderCosts(state.costs, refreshFarm);
  renderPending(ledger.list(scope()), { busy: state.saving || state.authBusy, onRetry: retryIntent, onCancel: cancelIntent });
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
  const suffixes=['/animals','/feed-lots','/feed-issues','/cost-summary'];
  const capturedScope=scope();
  const results = await Promise.allSettled(suffixes.map(async suffix=>state.offlineMode?cachedRead(suffix):api.request(base+suffix,{signal})));
  if (!farmGuard.current(ticket)) return;
  if (results.some(result => result.status === "rejected" && result.reason instanceof ApiError && result.reason.status === 401)) {
    removeSession("انتهت الجلسة. سجّل الدخول مجددًا للمتابعة."); return;
  }
  [state.animals, state.lots, state.issues, state.costs] = results.map((result, index) => listResource(result, index === 3 ? "by_currency" : "items"));
  if(!state.offlineMode)results.forEach((result,index)=>{
    if(result.status==='fulfilled'&&[state.animals,state.lots,state.issues,state.costs][index].status==='ready')rememberRead(suffixes[index],result.value,capturedScope);
  });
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
    const suffix=`/animals/${encodeURIComponent(id)}/weights`;
    const result = state.offlineMode?cachedRead(suffix):await api.request(farmPath()+suffix, { signal: weightAbort.signal });
    if (!weightGuard.current(ticket) || !farmGuard.current(farmTicket) || id !== state.selectedId) return;
    state.weights = listResource({ status: "fulfilled", value: result });
    if(state.weights.status==='ready'&&!state.offlineMode)rememberRead(suffix,result);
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

function openAllowed(slot,permission='herd.write') {
  if (!canWrite(permission) || !state.storageReady || state.saving || state.authBusy) return false;
  if (ledger.get(scope(), slot)) {
    notify("هناك طلب سابق لهذا الإجراء ينتظر التأكيد. أعد محاولته أو أنهِ متابعته قبل إدخال طلب آخر.", "warning");
    $("#pending-requests").scrollIntoView({ block: "start" }); return false;
  }
  return true;
}

function openIssue(lotId) {
  if (!openAllowed("issue",'operations.write') || $("#open-issue").disabled) return;
  forms.open("issue", { scope: scope() }, { animals: state.animals.items, lots: state.lots.items, lotId });
}

function openVoid(id) {
  const issue = state.issues.items.find(item => item.id === id);
  if (!issue || issue.state !== "active" || !openAllowed(`void:${id}`,'operations.write')) return;
  forms.open("void", { scope: scope(), issueId: id }, { issue, animals: state.animals.items, lots: state.lots.items });
}

function describe(kind, payload, context) {
  const base = farmPath();
  const tag = id => {const a=state.animals.items.find(animal=>animal.id===id);return a?.tag||a?.id||'حيوان غير متاح';};
  const lot = id => state.lots.items.find(entry => entry.id === id)?.name || "دفعة غير متاحة";
  const unit = payload.unit === "g" ? "غرام" : "كيلوغرام";
  const prefix = [["المزرعة", farm().name]];
  if (kind === "animal") return { slot: kind, path: `${base}/animals`, label: `تسجيل الحيوان ${payload.tag||'دون وسم'}`, summary: [...prefix, ["الوسم", payload.tag||'غير مسجّل'], ["النوع", speciesNames[payload.species]], ["الجنس", sexNames[payload.sex]], ["السلالة", payload.breed || "غير مسجّلة"], ["العمر", birthText(payload.birth)], ...(payload.birth.mode === "estimated" ? [["مصدر التقدير", payload.birth.source]] : []), ["الأم", payload.dam_id ? tag(payload.dam_id) : "غير مسجّلة"], ["الأب", payload.sire_id ? tag(payload.sire_id) : "غير مسجّل"]] };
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
  if (!context || context.scope !== scope() || !state.session || !canWrite(['animal','weight'].includes(kind)?'herd.write':'operations.write')) throw new InputError("", "تغيّرت الجلسة أو المزرعة. أغلق النافذة وافتح الإجراء مجددًا.");
  if (state.saving || state.authBusy) return;
  const description = describe(kind, payload, context);
  let intent;
  try { intent = await ledger.prepare(scope(), description.slot, description.path, payload, description.label, description.summary); }
  catch (error) {
    if (error instanceof IntentConflictError) throw new InputError("", "هناك محاولة سابقة غير محسومة لهذا الإجراء. تابعها من قائمة الطلبات التي تحتاج إلى تأكيد.");
    throw error;
  }
  await sendIntent(intent, kind);
}

async function submitDomain(payload,context){
  if(context.scope!==scope()||!canWrite(context.description.permission)||!(context.description.permissions||[]).every(canWrite)||!state.storageReady)throw new InputError('','تغيرت المزرعة أو الصلاحية؛ افتح الإجراء مجددًا.');
  const d=context.description;const intent=await ledger.prepare(scope(),d.slot,d.path,payload,d.label,d.summary,{receiptKind:d.receiptKind});
  await sendIntent(intent,'domain');
}
function closeForm(kind){if(kind==='domain')workbench.close();else if(kind)forms.close(kind);}

async function sendIntent(intent, formKind = null) {
  if (!state.session || intent.scope !== scope() || state.saving || state.authBusy) return;
  if(state.offlineMode||!navigator.onLine){closeForm(formKind);notify(state.offlineMode?'حُفظ الطلب محليًا. سجّل الدخول بالحساب نفسه ثم راجع المحاولة الأصلية لإرسالها.':'حُفظ الطلب على هذا الجهاز بانتظار الاتصال. أعد إرسال المحاولة الأصلية من القائمة عند عودة الشبكة.','warning');render();return;}
  state.saving=true;
  try{await ledger.start(intent,scope());}
  catch(error){state.saving=false;notify(friendlyError(error),'warning');await ledger.refresh();render();return;}
  forms.setBusy(true);workbench.setBusy(true);render();
  const controller = new AbortController(); mutationAbort = controller;
  const timeout = setTimeout(() => controller.abort(), 30000);
  let succeeded = false;
  try {
    const [expectedTenant,expectedActor,expectedFarm]=JSON.parse(intent.scope);
    const result = await api.request(intent.path, { method: "POST", body: intent.body, csrf: state.session.csrf_token, key: intent.key, mutation: true, signal: controller.signal,receiptKind:intent.receiptKind,expectedActor,expectedTenant,expectedFarm });
    if (!validReceipt(result,intent.receiptKind)) throw new UncertainResultError(new Error("Missing receipt identifier"));
    try{await ledger.complete(intent,result);}catch(error){throw new UncertainResultError(error);}
    succeeded = true;
    if (intent.scope === scope()) {
      closeForm(formKind);
      notify(`تم تأكيد ${intent.label}.`, "success");
      if ((intent.action||intent.slot) === "animal") { state.selectedId = result.id; state.page = "herd"; }
    }
  } catch (error) {
    try{
      if (error instanceof UncertainResultError) await ledger.uncertain(intent);
      else if(error instanceof ApiError&&[401,403,408,429].includes(error.status))await ledger.defer(intent);
      // A queued retry has no editable form to retain its rejected data. Keep
      // the original intent reviewable; a reviewed correction needs a new key.
      else if(error instanceof ApiError&&error.status===409&&!formKind)await ledger.conflict(intent,{code:error.code,message:friendlyError(error)});
      else await ledger.reject(intent);
    }
    catch(storageError){notify(friendlyError(storageError),'warning');}
    if (intent.scope === scope()) {
      if (error instanceof ApiError && error.status === 401) {
        closeForm(formKind);
        removeSession("انتهت الجلسة. سجّل الدخول مجددًا للمتابعة.");
      } else if (ledger.get(intent.scope, intent.slot)) {
        closeForm(formKind);
        notify(error instanceof UncertainResultError ? friendlyError(error) : `لم يمكن تأكيد الطلب السابق. ${friendlyError(error)} احتفظنا ببيانات المحاولة الأصلية.`, "warning");
      } else if (formKind==='domain')workbench.error(error);
      else if (formKind) forms.error(formKind, error);
      else notify(friendlyError(error), "error");
    }
  } finally {
    clearTimeout(timeout);
    if (mutationAbort === controller) { mutationAbort = null; state.saving = false; forms.setBusy(false);workbench.setBusy(false); }
    render();
  }
  if (succeeded && intent.scope === scope()) {
    // Reset the committed view before yielding to background farm/weight reads.
    // A late weight response must not erase a report the user selected meanwhile.
    workbench.refresh();await refreshFarm();
  }
  else if (intent.scope === scope() && ledger.get(intent.scope, intent.slot)) {
    $("#pending-title").tabIndex = -1; $("#pending-title").focus();
  }
}

async function retryIntent(intent) { await sendIntent(intent); }

async function cancelIntent(intent) {
  if (state.saving || intent.scope !== scope()) return;
  if (!window.confirm("قد يكون هذا الطلب قد حُفظ بالفعل. إنهاء المتابعة لا يُبطل أي عملية حُفظت، وإدخالها من جديد قد يكرّرها. تحقّق من السجلات أولًا. هل تريد إنهاء متابعة هذا الطلب؟")) return;
  try{await ledger.cancel(intent);notify("أُنهيت متابعة الطلب دون إبطال أي عملية قد تكون حُفظت. تحقّق من السجلات قبل إدخاله مجددًا.", "warning");}catch(error){notify(friendlyError(error),'warning');}render();
}

async function logout() {
  if (!state.session || state.saving || state.authBusy) return;
  if(state.offlineMode){removeSession('أُغلقت النسخة المحلية وبقيت الطلبات محفوظة للحساب نفسه.');return;}
  const unresolved = ledger.all();
  if (unresolved.length && !window.confirm("هناك طلبات محفوظة على هذا الجهاز. تبقى للحساب نفسه بعد تسجيل الدخول مجددًا ولا تُرسل بحساب آخر. هل تريد تسجيل الخروج؟")) return;
  state.authBusy = true; render();
  try {
    await api.logout(state.session.csrf_token);
    authChannel?.postMessage({type:'changed'});
    removeSession("تم تسجيل الخروج.");
  } catch (error) {
    let signedOut = error instanceof ApiError && error.status === 401;
    if (!signedOut) {
      try { await api.request("/api/session"); }
      catch (checkError) { signedOut = checkError instanceof ApiError && checkError.status === 401; }
    }
    if (signedOut) removeSession("تم تسجيل الخروج.");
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
    authChannel?.postMessage({type:'changed'});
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

$('#open-vault').addEventListener('click',async()=>{
  if(!state.session||state.offlineMode||state.saving||state.authBusy)return;
  if(vault.unlocked){try{await vault.save(readSnapshot());notify('حُدّثت النسخة المشفّرة بالسجلات المفتوحة.','success');}catch(error){vault.lock();notify(error.message,'warning');}return;}
  $('#vault-form').reset();$('#vault-confirm-field').hidden=false;$('#vault-confirm').required=true;$('#vault-error').hidden=true;$('#vault-dialog').showModal();
});
$('#close-vault').addEventListener('click',()=>{$('#vault-dialog').close();$('#vault-passphrase').value='';$('#vault-confirm').value='';});
$('#vault-action').addEventListener('change',()=>{const setup=$('#vault-action').value==='setup';$('#vault-confirm-field').hidden=!setup;$('#vault-confirm').required=setup;$('#vault-confirm').value='';});
$('#vault-form').addEventListener('submit',async event=>{
  event.preventDefault();if(!state.session||state.offlineMode||state.saving||state.authBusy)return;
  const captured=state.serial;const username=state.session.user.username;const phrase=$('#vault-passphrase').value;
  $('#vault-error').hidden=true;
  if($('#vault-action').value==='setup'&&phrase!==$('#vault-confirm').value){$('#vault-error').textContent='عبارتا الفتح غير متطابقتين.';$('#vault-error').hidden=false;return;}
  $('#vault-fields').disabled=true;
  try{
    if($('#vault-action').value==='setup')await vault.setup(username,phrase,readSnapshot());
    else {
      const current=await api.request('/api/session');
      if(!validSession(current))throw new ApiError(502,'invalid_response','Invalid session response');
      await vault.noteVerifiedSession(current);
      if(current.user.id!==state.session?.user.id||current.user.tenant_id!==state.session?.user.tenant_id||JSON.stringify(current.farms)!==JSON.stringify(state.session?.farms))
        throw new InputError('','تغير الحساب أو الصلاحيات. حدّث الصفحة ثم افتح النسخة المحلية من جديد.');
      const previous=await vault.unlockVerified(current,phrase);
      if(captured!==state.serial){vault.lock();return;}
      carryVerifiedReads(previous);
    }
    if(captured!==state.serial){vault.lock();return;}
    await vault.save(readSnapshot());$('#vault-dialog').close();
    notify('حُفظت نسخة مشفّرة. تُحدّث بالسجلات التي تفتحها حتى تسجيل الخروج. افتحها من شاشة الدخول عند انقطاع الاتصال.','success');
  }catch(error){vault.lock();if(captured===state.serial){$('#vault-error').textContent=error.message;$('#vault-error').hidden=false;}}
  finally{$('#vault-fields').disabled=false;$('#vault-passphrase').value='';$('#vault-confirm').value='';}
});
$('#offline-unlock-form').addEventListener('submit',async event=>{
  event.preventDefault();if(state.authBusy||state.saving)return;
  const ticket=++authEpoch;state.authBusy=true;$('#offline-unlock-error').hidden=true;render();
  try{
    const snapshot=await vault.unlock($('#offline-username').value,$('#offline-passphrase').value);
    if(ticket!==authEpoch){vault.lock();return;}
    await establishSession({user:snapshot.verifiedUser,farms:snapshot.farms,csrf_token:null},{offlineSnapshot:snapshot});
  }catch(error){vault.lock();$('#offline-unlock-error').textContent=error.message;$('#offline-unlock-error').hidden=false;}
  finally{$('#offline-passphrase').value='';state.authBusy=false;render();}
});
$('#offline-connect').addEventListener('click',()=>{
  if(!state.offlineMode||state.saving)return;
  const username=state.session.user.username;removeSession('سجّل الدخول للتحقق من الصلاحيات ثم راجع الطلبات المحفوظة لإرسالها.');$('#username').value=username;$('#password').focus();
});

$("#farm-select").addEventListener("change", async event => {
  const next = event.target.value;
  if (state.saving || state.authBusy || !state.session?.farms.some(item => item.id === next)) { event.target.value = state.farmId || ""; return; }
  invalidateContext(); state.farmId = next; resetResources(); resetFilters(); notify("");
  await refreshFarm();
});
$("#logout").addEventListener("click", logout);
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
$("#open-lot").addEventListener("click", () => { if (openAllowed("lot",'operations.write')) forms.open("lot", { scope: scope() }); });
$("#open-issue").addEventListener("click", () => openIssue());
$("#timezone-label").textContent = timezoneName();
window.addEventListener("beforeunload", event => {
  if (state.saving) { event.preventDefault(); event.returnValue = ""; }
});
window.addEventListener('online',()=>{if(state.session&&ledger.hasPending())notify('عاد الاتصال. راجع الطلبات المحفوظة ثم أعد المحاولة نفسها.','warning');});
window.addEventListener('offline',()=>{if(state.session)notify('الاتصال غير متاح. تحفظ العمليات على هذا الجهاز إلى حين إعادة المحاولة.','warning');});
window.addEventListener('focus',()=>reconcileAccount());

api.request('/api/oidc/config').then(config=>{
  if(!config?.enabled)return;
  const oidc=button('الدخول بحساب المؤسسة',async()=>{
    try{oidc.disabled=true;const result=await api.request('/api/oidc/start',{method:'POST',body:'{}'});
      const target=new URL(result.authorization_url);if(!['http:','https:'].includes(target.protocol))throw new Error('Invalid provider URL');window.location.assign(target.href);
    }catch(error){loginNotice=friendlyError(error);renderLoginNotice();oidc.disabled=false;}
  },'secondary wide');oidc.id='oidc-login';$('#login-form').after(oidc);
}).catch(()=>{});
if('serviceWorker' in navigator)navigator.serviceWorker.register('/sw.js',{scope:'/'}).catch(()=>{
  // Durable operations remain available; the shell may need connectivity after reload.
});

try { await establishSession(await api.request("/api/session")); }
catch (error) {
  if (error instanceof ApiError && error.status === 401) loginNotice = "";
  else loginNotice = "تعذر التحقق من الجلسة الحالية. يمكنك محاولة تسجيل الدخول عند توفر الاتصال.";
  renderLoginNotice(); render();
}

import { $, element, amount, moment, birthText, speciesNames, sexNames, fact, table, resourceState, empty, button } from "./ui.mjs";

const zero = value => /^0+(?:\.0+)?$/.test(String(value));
const animalTag = (animals, id) => {const a=animals.find(animal=>animal.id===id);return a?(a.tag||`دون وسم · ${a.id}`):'حيوان غير متاح';};
const lotName = (lots, id) => lots.find(lot => lot.id === id)?.name || "دفعة غير متاحة";

/** Plain presentation data; missing legacy values are never reconstructed. */
export function originalQuantityFact(record) {
  if (typeof record.original_quantity !== "string" || !/^\d+(?:\.\d+)?$/.test(record.original_quantity) || !["kg", "g"].includes(record.original_unit)) return null;
  return { quantity: record.original_quantity, unit: record.original_unit };
}

export function originalCostFact(record) {
  return typeof record.original_total_cost === "string" && /^\d+(?:\.\d+)?$/.test(record.original_total_cost) ? record.original_total_cost : null;
}

export function recordAuditFacts(record) {
  const facts = [
    { field: "recorded_at", label: "وقت التسجيل", kind: "time", value: record.recorded_at ?? null },
    { field: "recorded_by", label: "معرّف المسجّل", kind: "text", value: record.recorded_by ?? null },
  ];
  if (record.state === "voided") facts.push(
    { field: "void_reason", label: "سبب الإبطال", kind: "text", value: record.void_reason ?? null },
    { field: "voided_at", label: "وقت الإبطال", kind: "time", value: record.voided_at ?? null },
    { field: "voided_by", label: "معرّف منفّذ الإبطال", kind: "text", value: record.voided_by ?? null },
  );
  return facts;
}

function auditDetails(record) {
  const details = element("details", "caption");
  const voided = record.state === "voided";
  details.open = voided;
  details.append(element("summary", "", voided ? "تفاصيل التسجيل والإبطال" : "تفاصيل التسجيل"));
  if(record.id)details.append(element('p','caption',`معرّف السجل: ${record.id}`));
  for (const item of recordAuditFacts(record)) {
    const line = element("p");
    line.append(element("span", "small-label", `${item.label}: `));
    line.append(item.kind === "time" && item.value ? moment(item.value) : element("bdi", "", item.value || "غير متاح"));
    details.append(line);
  }
  return details;
}

function quantityReadback(normalized, record) {
  const node = element("div");
  node.append(amount(normalized, "كغ"));
  const original = originalQuantityFact(record);
  const line = element("p", "caption", original ? "الكمية الأصلية: " : "الكمية الأصلية غير متاحة");
  if (original) line.append(amount(original.quantity, original.unit === "g" ? "غ" : "كغ"));
  node.append(line);
  return node;
}

function receiptCostReadback(lot) {
  const node = element("div");
  node.append(amount(lot.total_cost, lot.currency));
  const original = originalCostFact(lot);
  const line = element("p", "caption", original === null ? "التكلفة الأصلية غير متاحة" : "التكلفة المدخلة: ");
  if (original !== null) line.append(amount(original, lot.currency));
  node.append(line);
  return node;
}

export function renderAnimals(resource, { species, query, selectedId, onSelect, onRefresh, onReset }) {
  $("#animal-count").textContent = resource.status === "ready" ? `${resource.items.length} حيوان مسجّل في المزرعة` : resource.status === "loading" ? "جارٍ التحميل…" : "تعذر تحميل السجلات";
  $("#nav-herd-count").textContent = resource.status === "ready" ? String(resource.items.length) : "—";
  const target = $("#animal-list");
  if (!resourceState(target, resource, { emptyTitle: "لا توجد حيوانات مسجّلة", emptyCopy: "لم تُسجّل حيوانات في هذه المزرعة بعد. تظهر هنا هويتها وعمرها بعد حفظها.", retry: onRefresh })) return;
  const matching = resource.items.filter(animal => (species === "all" || animal.species === species) && String(animal.tag||animal.id).normalize("NFKC").toLocaleLowerCase().includes(query.normalize("NFKC").trim().toLocaleLowerCase()));
  if (!matching.length) {
    target.append(empty("لا توجد نتائج مطابقة", "جرّب نوعًا آخر أو غيّر الوسم الذي تبحث عنه.", button("مسح عوامل التصفية", onReset)));
    return;
  }
  $("#animal-count").textContent = `عرض ${matching.length} من ${resource.items.length} حيوان`;
  target.append(table(["الوسم", "النوع", "الجنس", "معلومة العمر", "الملف"], matching.map(animal => {
    const open = button(selectedId === animal.id ? "الملف مفتوح" : "عرض الملف", () => onSelect(animal.id), "quiet small");
    open.setAttribute("aria-label", `عرض ملف الحيوان ${animal.tag||animal.id}`);
    return [animal.tag||`دون وسم · ${animal.id}`, speciesNames[animal.species] || animal.species, sexNames[animal.sex] || "غير معروف", birthText(animal.birth), open];
  }), "قائمة حيوانات المزرعة"));
}

export function renderProfile(animal, animals, weights, { onRefresh }) {
  const panel = $("#animal-profile");
  panel.hidden = !animal;
  if (!animal) return;
  $("#profile-title").textContent = animal.tag||'حيوان دون وسم';
  const age = element("span", "", birthText(animal.birth));
  if (animal.birth?.mode === "estimated") age.append(element("p", "caption", `مصدر التقدير: ${animal.birth.source}`));
  $("#profile-facts").replaceChildren(
    fact("النوع", speciesNames[animal.species] || animal.species), fact("الجنس", sexNames[animal.sex] || "غير معروف"),
    fact("السلالة", animal.breed || "غير مسجّلة"), fact("العمر", age),
    fact('معرّف الحيوان الثابت',animal.id),fact('الحالة',({active:'نشط',dead:'نافق',sold:'مباع',transferred:'منقول'})[animal.status]||animal.status||'غير مسجّلة'),
    fact('الغرض',({milk:'الحليب',meat:'اللحم',breeding:'التكاثر',fattening:'التسمين',mixed:'مختلط',replacement:'الإحلال',other:'غرض آخر'})[animal.purpose]||animal.purpose||'غير مسجّل'),
    fact("الأم", animal.dam_id ? animalTag(animals, animal.dam_id) : "غير مسجّلة"),
    fact("الأب", animal.sire_id ? animalTag(animals, animal.sire_id) : "غير مسجّل"),
    fact("وقت تسجيل الحيوان", moment(animal.recorded_at)), fact("معرّف المسجّل", animal.recorded_by ?? "غير متاح"), fact("إصدار السجل", animal.version),
  );
  const target = $("#weight-list");
  if (!resourceState(target, weights, { emptyTitle: "لا توجد أوزان مسجّلة", emptyCopy: "تظهر هنا الأوزان الفردية مع تاريخ القياس وطريقته ومصدره.", retry: onRefresh })) return;
  target.append(table(["الوزن بالكيلوغرام", "القياس الأصلي", "وقت القياس", "الطريقة", "المصدر", "التسجيل"], weights.items.map(weight => [
    amount(weight.quantity_kg, "كغ"), amount(weight.quantity ?? weight.original_quantity, (weight.unit ?? weight.original_unit) === "g" ? "غ" : "كغ"),
    moment(weight.observed_at), weight.method, weight.source, auditDetails(weight),
  ]), `الأوزان المسجّلة للحيوان ${animal.tag}`));
}

export function renderLots(resource, { canWrite, busy, onIssue, onRefresh, issueBlocked }) {
  const target = $("#lot-list");
  if (!resourceState(target, resource, { emptyTitle: "لا توجد دفعات علف", emptyCopy: "تظهر الكمية المتبقية وتكلفة كل دفعة بعد تسجيل استلامها.", retry: onRefresh })) return;
  const headings = ["الدفعة", "وقت الاستلام", "الرصيد المتبقي", "الكمية المستلمة", "تكلفة الشراء", "التكلفة المتبقية"];
  if (canWrite) headings.push("الصرف");
  target.append(table(headings, resource.items.map(lot => {
    const name = element("div", "", lot.name);
    if (zero(lot.remaining_quantity_kg)) name.append(element("p", "caption", "نفد الرصيد"));
    name.append(auditDetails(lot));
    const row = [name, moment(lot.received_at), amount(lot.remaining_quantity_kg, "كغ"), quantityReadback(lot.opening_quantity_kg, lot), receiptCostReadback(lot), amount(lot.remaining_cost, lot.currency)];
    if (canWrite) {
      const action = button("صرف", () => onIssue(lot.id), "quiet small", busy || issueBlocked || zero(lot.remaining_quantity_kg));
      action.setAttribute("aria-label", `صرف علف من دفعة ${lot.name}`);
      row.push(action);
    }
    return row;
  }), "دفعات العلف ورصيدها"));
}

export function renderIssues(resource, animals, lots, { canWrite, busy, onVoid, onRefresh, voidBlocked }) {
  const target = $("#issue-list");
  if (!resourceState(target, resource, { emptyTitle: "لا توجد عمليات صرف", emptyCopy: "تظهر هنا عمليات صرف العلف للحيوانات، وتبقى العمليات المبطلة محفوظة في السجل.", retry: onRefresh })) return;
  const headings = ["الحيوان والدفعة", "الكمية", "تكلفة الصرف", "وقت الصرف", "الحالة", "الملاحظة"];
  if (canWrite) headings.push("الإجراء");
  target.append(table(headings, resource.items.map(issue => {
    const targetLabel = element("div", "", animalTag(animals, issue.animal_id));
    targetLabel.append(element("p", "caption", lotName(lots, issue.lot_id)));
    const status = element("div");
    status.append(element("span", `status-badge ${issue.state === "voided" ? "voided" : ""}`, issue.state === "voided" ? "مبطل" : issue.state === "active" ? "فعّال" : "حالة غير معروفة"), element("p", "caption", `الإصدار ${issue.version}`));
    status.append(auditDetails(issue));
    const row = [targetLabel, quantityReadback(issue.quantity_kg, issue), amount(issue.cost, issue.currency), moment(issue.occurred_at), status, issue.note || "—"];
    if (canWrite) {
      if (issue.state === "active") {
        const action = button("إبطال الصرف", () => onVoid(issue.id), "danger-text small", busy || voidBlocked(issue.id));
        action.setAttribute("aria-label", `إبطال صرف العلف للحيوان ${animalTag(animals, issue.animal_id)} بتاريخ ${issue.occurred_at}`);
        row.push(action);
      } else row.push("—");
    }
    return row;
  }), "عمليات صرف العلف"));
}

export function renderCosts(resource, onRefresh) {
  const target = $("#cost-list");
  if (!resourceState(target, resource, { emptyTitle: "لا توجد تكاليف مسجّلة", emptyCopy: "بعد استلام أول دفعة علف، تظهر تكلفة الشراء ومصروف الصرف لكل عملة على حدة.", retry: onRefresh })) return;
  const grid = element("div", "cost-grid");
  for (const cost of resource.items) {
    const card = element("section", "currency-card");
    const heading = element("h2", "", cost.currency);
    const list = element("dl");
    const acquisition = element("dd"); acquisition.append(element("bdi", "number", ""));
    acquisition.replaceChildren(amount(cost.acquisition_cost, cost.currency));
    const expense = element("dd"); expense.append(amount(cost.feed_expense, cost.currency));
    list.append(element("dt", "", "تكلفة شراء الدفعات"), acquisition, element("dt", "", "مصروف صرف العلف الفعّال"), expense);
    card.append(heading, list); grid.append(card);
  }
  target.append(grid);
}

export function renderPending(entries, { busy, onRetry, onCancel }) {
  $("#pending-requests").hidden = entries.length === 0;
  const target = $("#pending-list"); target.replaceChildren();
  for (const { intent, state, conflict } of entries) {
    const card = element("article", "pending-card");
    card.append(element("h3", "", intent.label), element("p", "", state === "sending" ? "الطلب قيد الإرسال أو تنتظر محاولته انتهاء المهلة. يُحفظ مفتاحه نفسه." : state==='ready'?'محفوظ على هذا الجهاز ولم يبدأ إرساله.':state==='conflict'?'أعاد الخادم تعارضًا. راجع البيانات الأصلية والسجلات الحالية، ثم أنهِ المتابعة وافتح إجراءً مصححًا عند الحاجة. إعادة المحاولة تحتفظ بالمفتاح والبيانات والنسخة الأصلية.':'لم يصل تأكيد الحفظ. قد يكون الطلب قد حُفظ بالفعل. إعادة المحاولة ترسل البيانات الأصلية نفسها دون إنشاء طلب جديد.'));
    if(state==='conflict'&&conflict?.message)card.append(element('p','notice notice-warning',conflict.message));
    const details = element("details"); details.append(element("summary", "", "مراجعة البيانات المرسلة"));
    const list = element("dl");
    for (const [label, value] of intent.summary) list.append(element("dt", "", label), element("dd", "", value));
    details.append(list); card.append(details);
    const actions = element("div", "pending-actions");
    actions.append(button("إعادة المحاولة نفسها", () => onRetry(intent), "primary small", busy), button("إنهاء متابعة الطلب", () => onCancel(intent), "secondary small", busy));
    card.append(actions); target.append(card);
  }
}

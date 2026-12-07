import { $, $$, speciesNames, selectOptions, timezoneName } from "./ui.mjs";
import { animalPayload, weightPayload, lotPayload, issuePayload, voidPayload, localDateTimeValue, localDateTimeToOffset, utcCalendarDate, formatDecimal } from "./serialization.mjs";
import { friendlyError } from "./api.mjs";

const serializers = { animal: animalPayload, weight: weightPayload, lot: lotPayload, issue: issuePayload, void: voidPayload };

export class Forms {
  constructor(onSubmit) {
    this.onSubmit = onSubmit;
    this.contexts = new Map();
    this.busy = false;
    this.animals = [];
    for (const kind of Object.keys(serializers)) {
      const form = $(`#${kind}-form`);
      form.addEventListener("submit", async event => {
        event.preventDefault();
        if (this.busy) return;
        this.clearError(kind);
        try {
          const payload = serializers[kind](Object.fromEntries(new FormData(form)));
          await this.onSubmit(kind, payload, this.contexts.get(kind));
        } catch (error) { this.error(kind, error); }
      });
      form.addEventListener("input", event => {
        if (event.target instanceof HTMLElement) event.target.removeAttribute("aria-invalid");
      });
      const dialog = $(`#${kind}-dialog`);
      dialog.addEventListener("cancel", event => { if (this.busy) event.preventDefault(); });
    }
    $$('[data-close-dialog]').forEach(control => control.addEventListener("click", () => { if (!this.busy) control.closest("dialog").close(); }));
    $("#birth-mode").addEventListener("change", () => this.birthFields());
    $("#animal-species").addEventListener("change", () => this.parents());
    $$('input[type="datetime-local"]').forEach(input => input.addEventListener("input", () => this.timestamp(input)));
    $$(".timezone-hint").forEach(node => { node.textContent = `حسب المنطقة الزمنية لجهازك: ${timezoneName()}. يظهر الوقت المرسل وفارق UTC أدناه.`; });
  }

  clearError(kind) {
    const form = $(`#${kind}-form`);
    const error = form.querySelector("[data-form-error]");
    error.hidden = true; error.textContent = "";
    form.querySelectorAll("[aria-invalid]").forEach(input => input.removeAttribute("aria-invalid"));
  }

  error(kind, error) {
    const form = $(`#${kind}-form`);
    const message = form.querySelector("[data-form-error]");
    message.textContent = friendlyError(error); message.hidden = false;
    const field = error.field && form.elements.namedItem(error.field);
    if (field && typeof field.focus === "function") {
      field.setAttribute("aria-invalid", "true");
      if (this.busy) queueMicrotask(() => field.focus()); else field.focus();
    } else {
      message.tabIndex = -1;
      if (this.busy) queueMicrotask(() => message.focus()); else message.focus();
    }
  }

  birthFields() {
    const mode = $("#birth-mode").value;
    for (const value of ["known", "estimated"]) {
      const fields = $(`#birth-${value}-fields`);
      fields.hidden = mode !== value;
      fields.disabled = mode !== value;
    }
  }

  parents() {
    const species = $("#animal-species").value;
    selectOptions($("#animal-dam"), this.animals.filter(animal => animal.species === species && animal.sex === "female"), "الأم غير مسجّلة", animal => animal.tag||animal.id);
    selectOptions($("#animal-sire"), this.animals.filter(animal => animal.species === species && animal.sex === "male"), "الأب غير مسجّل", animal => animal.tag||animal.id);
  }

  timestamp(input) {
    const output = document.querySelector(`[data-timestamp-for="${input.id}"]`);
    if (!output) return;
    try { output.textContent = input.value ? localDateTimeToOffset(input.value, input.name) : ""; }
    catch { output.textContent = "راجع التاريخ والوقت"; }
  }

  open(kind, context, { animals = [], lots = [], animal, lotId, issue } = {}) {
    if (this.busy) return;
    this.closeAll();
    const form = $(`#${kind}-form`);
    form.reset(); this.clearError(kind);
    this.contexts.set(kind, Object.freeze({ ...context }));
    if (kind === "animal") { this.animals = animals; this.parents(); this.birthFields(); }
    if (kind === "weight") $("#weight-target").textContent = `الحيوان: ${animal.tag||animal.id}`;
    if (kind === "issue") {
      selectOptions($("#issue-lot"), lots.filter(lot => !/^0+(?:\.0+)?$/.test(lot.remaining_quantity_kg)), "اختر دفعة العلف", lot => `${lot.name} — المتبقي ${formatDecimal(lot.remaining_quantity_kg)} كغ · ${lot.currency}`);
      selectOptions($("#issue-animal"), animals, "اختر الحيوان", entry => `${entry.tag||entry.id} · ${speciesNames[entry.species]}`);
      if (lotId) $("#issue-lot").value = lotId;
    }
    if (kind === "void") {
      const tag = animals.find(entry => entry.id === issue.animal_id)?.tag || "حيوان غير متاح";
      const lot = lots.find(entry => entry.id === issue.lot_id)?.name || "دفعة غير متاحة";
      $("#void-summary").textContent = `${tag} · ${lot} · الصرف الأصلي: ${formatDecimal(issue.quantity_kg)} كغ · ${formatDecimal(issue.cost)} ${issue.currency}`;
      $("#void-version").value = String(issue.version);
    }
    form.querySelectorAll('input[type="datetime-local"]').forEach(input => { input.value = localDateTimeValue(); this.timestamp(input); });
    if (kind === "animal") {
      const today = utcCalendarDate();
      $("#birth-date").max = today; $("#birth-as-of").max = today;
      $("#birth-date-cutoff").textContent = `آخر تاريخ مسموح بحسب يوم UTC: ${today}.`;
      $("#birth-estimate-cutoff").textContent = `آخر تاريخ مسموح بحسب يوم UTC: ${today}.`;
    }
    $(`#${kind}-dialog`).showModal();
  }

  setBusy(busy) {
    this.busy = busy;
    for (const kind of Object.keys(serializers)) {
      const dialog = $(`#${kind}-dialog`);
      dialog.querySelectorAll('[data-form-fields]').forEach(fields => { fields.disabled = busy; });
      dialog.querySelectorAll('button').forEach(control => { control.disabled = busy; });
    }
  }

  close(kind) { $(`#${kind}-dialog`).close(); this.contexts.delete(kind); }
  closeAll() { $$('dialog[open]').forEach(dialog => dialog.close()); this.contexts.clear(); }
}

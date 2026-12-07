/** In-memory immutable mutation intents, partitioned by session and farm. */
export class IntentConflictError extends Error {
  constructor() {
    super("An unresolved request already exists for this action.");
    this.name = "IntentConflictError";
  }
}

export class IntentLedger {
  constructor(makeKey = () => {
    if (typeof globalThis.crypto.randomUUID === "function") return globalThis.crypto.randomUUID();
    const bytes = globalThis.crypto.getRandomValues(new Uint8Array(24));
    return `request-${[...bytes].map(value => value.toString(16).padStart(2, "0")).join("")}`;
  }) {
    this.makeKey = makeKey;
    this.entries = new Map();
  }

  address(scope, slot) { return JSON.stringify([scope, slot]); }

  prepare(scope, slot, path, payload, label, summary = []) {
    const address = this.address(scope, slot);
    if (this.entries.has(address)) throw new IntentConflictError();
    const intent = {
      scope, slot, path, key: this.makeKey(), body: JSON.stringify(payload), label,
      summary: summary.map(([name, value]) => Object.freeze([String(name), String(value)])),
    };
    Object.freeze(intent.summary);
    Object.freeze(intent);
    this.entries.set(address, { intent, state: "ready", retrying: false, retired: false });
    return intent;
  }

  entry(intent) {
    const entry = this.entries.get(this.address(intent.scope, intent.slot));
    if (!entry || entry.intent !== intent) throw new IntentConflictError();
    return entry;
  }

  start(intent, currentScope) {
    const entry = this.entry(intent);
    if (intent.scope !== currentScope || entry.retired || !["ready", "uncertain"].includes(entry.state)) {
      throw new IntentConflictError();
    }
    entry.retrying = entry.state === "uncertain";
    entry.state = "sending";
  }

  uncertain(intent) { this.entry(intent).state = "uncertain"; }
  complete(intent) { this.entry(intent); this.entries.delete(this.address(intent.scope, intent.slot)); }

  reject(intent) {
    const entry = this.entry(intent);
    // Reauthorization or another rejection on retry cannot establish the first outcome.
    if (entry.retrying) entry.state = "uncertain";
    else this.complete(intent);
  }

  cancel(intent) {
    const entry = this.entry(intent);
    if (entry.state === "sending") throw new IntentConflictError();
    this.complete(intent);
  }

  get(scope, slot) { return this.entries.get(this.address(scope, slot)); }
  list(scope) { return [...this.entries.values()].filter(entry => entry.intent.scope === scope && !entry.retired); }
  all() { return [...this.entries.values()]; }
  hasPending() { return this.entries.size > 0; }

  retireSession(sessionPrefix) {
    for (const entry of this.entries.values()) {
      if (entry.intent.scope.startsWith(sessionPrefix)) entry.retired = true;
    }
  }

  clearRetired() {
    for (const [address, entry] of this.entries) if (entry.retired) this.entries.delete(address);
  }

  clearSession(sessionPrefix) {
    for (const [address, entry] of this.entries) {
      if (entry.intent.scope.startsWith(sessionPrefix)) this.entries.delete(address);
    }
  }
}

/** Abort is an optimization; the generation comparison is the authority. */
export class EpochGuard {
  constructor() { this.value = 0; }
  advance() { this.value += 1; return this.value; }
  capture() { return this.value; }
  current(ticket) { return ticket === this.value; }
}

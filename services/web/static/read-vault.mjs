/** Encrypted farm read replica. Unlocking it never establishes a server session. */
import {coreCollections} from './core-catalog.mjs';
import {operationCollections} from './operations-catalog.mjs';
import {completionCollections} from './completion-catalog.mjs';

const readRoutes = [...coreCollections, ...operationCollections, ...completionCollections.filter(row=>!row.liveAuthority),
  ...['/animals','/feed-lots','/feed-issues','/cost-summary'].map(path => ({path}))];
const DATABASE = 'livestock-read-vault-v1';
const STORE = 'vaults';
const ITERATIONS = 600000;
const LIMIT = 12 * 1024 * 1024;
const encoder = new TextEncoder();
const decoder = new TextDecoder('utf-8', { fatal: true });
const fields = ['verifiedUser', 'farms', 'verified_at', 'farmData'];
const datasets = new Set(['animals', 'lots', 'issues', 'costs', 'groups', 'collections']);
const sensitive = /^(?:password|passphrase|authorization|cookie|set-cookie|(?:access|refresh|id|csrf)_?token|token|client_?secret|session_?token)$/i;

function plainObject(value) {
  return value !== null && typeof value === 'object' &&
    (Object.getPrototypeOf(value) === Object.prototype || Object.getPrototypeOf(value) === null);
}

function normalizedUser(value) {
  if (typeof value !== 'string') throw new TypeError('أدخل اسم الحساب.');
  const result = value.normalize('NFKC').trim().toLowerCase();
  if (!result || result.length > 128) throw new TypeError('اسم الحساب غير صالح.');
  return result;
}

function checkValues(value, tenant, farm) {
  if (value === null || typeof value === 'string' || typeof value === 'boolean' || Number.isFinite(value)) return;
  if (Array.isArray(value)) {
    value.forEach(item => checkValues(item, tenant, farm));
    return;
  }
  if (!plainObject(value)) throw new TypeError('تتطلب النسخة بيانات JSON محددة.');
  for (const [key, item] of Object.entries(value)) {
    if (sensitive.test(key)) throw new TypeError('لا تُحفظ بيانات تسجيل الدخول في النسخة المحلية.');
    if (key === 'tenant_id' && item !== tenant || key === 'farm_id' && farm && item !== farm)
      throw new TypeError('السجل خارج نطاق النسخة المحلية.');
    checkValues(item, tenant, farm);
  }
}

function admittedCollection(suffix) {
  if (typeof suffix !== 'string' || suffix.length > 4096 || !suffix.startsWith('/') ||
      /[#\\]/.test(suffix) || suffix.includes('//')) return false;
  const [path, query] = suffix.split(/\?(.*)/s);
  const parts = path.split('/');
  return readRoutes.some(route => {
    const expected = route.path.split('/');
    if (expected.length !== parts.length || !expected.every((part, i) =>
      part.startsWith('{$') ? /^[a-zA-Z0-9_-]{1,128}$/.test(parts[i]) : part === parts[i])) return false;
    const filters = new Set((route.queryfields || route.fields || []).map(field => field.name));
    return [...new URLSearchParams(query).keys()].every(key => !key.startsWith('$') && filters.has(key));
  });
}

function checkedSnapshot(value, username, active = null) {
  if (!plainObject(value) || Object.keys(value).length !== fields.length || !fields.every(k => Object.hasOwn(value, k)))
    throw new TypeError('بنية النسخة المحلية غير صالحة.');
  const user = value.verifiedUser;
  if (!plainObject(user) || ![user.id, user.tenant_id].every(v => typeof v === 'string' && v && v.length <= 128) ||
      normalizedUser(user.username) !== username || (active && (user.id !== active.actor || user.tenant_id !== active.tenant)))
    throw new TypeError('هوية النسخة المحلية لا تطابق الحساب.');
  if (typeof value.verified_at !== 'string' || !Number.isFinite(Date.parse(value.verified_at)) ||
      !Array.isArray(value.farms) || !plainObject(value.farmData)) throw new TypeError('بيانات المزارع غير صالحة.');
  const farms = new Set();
  for (const farm of value.farms) {
    if (!plainObject(farm) || typeof farm.id !== 'string' || !farm.id || farms.has(farm.id))
      throw new TypeError('معرّفات المزارع غير صالحة.');
    farms.add(farm.id);
  }
  checkValues(user, user.tenant_id);
  checkValues(value.farms, user.tenant_id);
  for (const [farm, rows] of Object.entries(value.farmData)) {
    if (!farms.has(farm) || !plainObject(rows) || Object.keys(rows).some(k => !datasets.has(k)))
      throw new TypeError('موارد النسخة خارج نطاق المزارع الموثقة.');
    if (Object.hasOwn(rows, 'collections') && (!plainObject(rows.collections) ||
        Object.keys(rows.collections).some(key => !admittedCollection(key))))
      throw new TypeError('مسار سجل القراءة خارج نطاق الموارد المعتمدة.');
    checkValues(rows, user.tenant_id, farm);
  }
  const bytes = encoder.encode(JSON.stringify(value));
  if (bytes.length > LIMIT) throw new RangeError('تجاوزت نسخة القراءة المحلية حد التخزين.');
  return bytes;
}

async function accountIndex(user) {
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(user)));
  return Array.from(digest, b => b.toString(16).padStart(2, '0')).join('');
}

async function keyFrom(phrase, salt) {
  if (typeof phrase !== 'string' || phrase.length < 12 || phrase.length > 1024)
    throw new TypeError('اختر عبارة محلية مستقلة بين ١٢ و١٠٢٤ محرفًا.');
  const material = await crypto.subtle.importKey('raw', encoder.encode(phrase), 'PBKDF2', false, ['deriveKey']);
  return crypto.subtle.deriveKey({name:'PBKDF2', hash:'SHA-256', iterations:ITERATIONS, salt}, material,
    {name:'AES-GCM', length:256}, false, ['encrypt', 'decrypt']);
}

function algorithm(index, iv, revision) {
  return {name:'AES-GCM', iv, tagLength:128, additionalData:encoder.encode(DATABASE + '/' + index + '/' + revision)};
}

async function openDatabase() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DATABASE, 1);
    req.onupgradeneeded = () => req.result.createObjectStore(STORE, {keyPath:'index'});
    req.onerror = () => reject(req.error);
    req.onblocked = () => reject(new Error('تعذر فتح نسخة القراءة المحلية.'));
    req.onsuccess = () => resolve(req.result);
  });
}

function unlockError() {
  return new Error('تعذر فتح نسخة هذا الحساب بعبارة المرور المحلية.');
}

export class ReadVault {
  #active = null;
  #generation = 0;
  #transactions = new Set();
  #writes = Promise.resolve();

  get unlocked() { return this.#active !== null; }

  lock() {
    this.#generation++;
    this.#active = null;
    for (const tx of this.#transactions) {
      try { tx.abort(); } catch { /* Already committed or aborted. */ }
    }
  }

  #check(generation) {
    if (generation !== this.#generation) throw new Error('تغير الحساب أو أغلقت النسخة المحلية.');
  }

  async #record(index, generation, replacement = null, expected = null) {
    const db = await openDatabase();
    try {
      this.#check(generation);
      return await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE, replacement ? 'readwrite' : 'readonly', {durability:replacement ? 'strict' : 'default'});
        this.#transactions.add(tx);
        const store = tx.objectStore(STORE);
        let result, failure;
        tx.oncomplete = () => { this.#transactions.delete(tx); resolve(result); };
        tx.onabort = () => { this.#transactions.delete(tx); reject(failure || tx.error || unlockError()); };
        const req = store.get(index);
        req.onsuccess = () => {
          try {
            this.#check(generation);
            result = req.result;
            if (!replacement) return;
            if ((expected === null && result) || (expected !== null && result?.revision !== expected))
              throw new Error('تغيرت النسخة المحلية أو أنها موجودة مسبقًا. افتحها من جديد.');
            store.put(replacement);
          } catch (error) { failure = error; tx.abort(); }
        };
      });
    } finally { db.close(); }
  }

  async setup(username, passphrase, snapshot) {
    const normalized = normalizedUser(username);
    const bytes = checkedSnapshot(snapshot, normalized);
    const {id:actor, tenant_id:tenant} = snapshot.verifiedUser;
    this.lock();
    const generation = this.#generation;
    const index = await accountIndex(normalized);
    const salt = crypto.getRandomValues(new Uint8Array(16));
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const key = await keyFrom(passphrase, salt);
    const ciphertext = await crypto.subtle.encrypt(algorithm(index, iv, 1), key, bytes);
    await this.#record(index, generation, {index,salt,iv,ciphertext,revision:1});
    this.#check(generation);
    this.#active = {index, salt, key, revision:1, username:normalized, actor, tenant};
  }

  async unlock(username, passphrase) {
    this.lock();
    const generation = this.#generation;
    const normalized = normalizedUser(username);
    const index = await accountIndex(normalized);
    const stored = await this.#record(index, generation);
    if (!stored || !(stored.salt instanceof Uint8Array) || stored.salt.length !== 16 ||
        !(stored.iv instanceof Uint8Array) || stored.iv.length !== 12 || !(stored.ciphertext instanceof ArrayBuffer) ||
        stored.ciphertext.byteLength > LIMIT + 16 || !Number.isSafeInteger(stored.revision) || stored.revision < 1)
      throw unlockError();
    const key = await keyFrom(passphrase, stored.salt);
    let snapshot;
    try {
      const bytes = await crypto.subtle.decrypt(algorithm(index, stored.iv, stored.revision), key, stored.ciphertext);
      snapshot = JSON.parse(decoder.decode(bytes));
      checkedSnapshot(snapshot, normalized);
    } catch { throw unlockError(); }
    this.#check(generation);
    this.#active = {index, salt:stored.salt, key, revision:stored.revision,
      username:normalized, actor:snapshot.verifiedUser.id, tenant:snapshot.verifiedUser.tenant_id};
    return snapshot;
  }

  async save(snapshot) {
    const active = this.#active;
    if (!active) throw new Error('افتح النسخة المحلية قبل تحديثها.');
    const generation = this.#generation;
    const bytes = checkedSnapshot(snapshot, active.username, active);
    const write = this.#writes.then(async () => {
      this.#check(generation);
      const iv = crypto.getRandomValues(new Uint8Array(12));
      const revision = active.revision + 1;
      const ciphertext = await crypto.subtle.encrypt(algorithm(active.index, iv, revision), active.key, bytes);
      await this.#record(active.index, generation, {index:active.index,salt:active.salt,iv,ciphertext,revision}, active.revision);
      this.#check(generation);
      active.revision = revision;
    });
    this.#writes = write.catch(() => {});
    return write;
  }
}

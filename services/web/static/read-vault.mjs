/** Encrypted farm read replica. Unlocking it never establishes a server session. */
import {admittedReadCollection} from './read-policy.mjs';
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
        Object.keys(rows.collections).some(key => !admittedReadCollection(key))))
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

async function authorityFingerprint(user,farms){
  if(!plainObject(user)||typeof user.id!=='string'||typeof user.tenant_id!=='string'||!Array.isArray(farms))throw unlockError();
  const scope={actor:user.id,tenant:user.tenant_id,farms:farms.map(farm=>({id:farm.id,role:farm.role,
    permissions:Array.isArray(farm.permissions)?[...new Set(farm.permissions)].sort():null})).sort((a,b)=>a.id.localeCompare(b.id))};
  return accountIndex(JSON.stringify(scope));
}

function authorityError(){
  return new Error('تغيرت الصلاحيات المتحققة لهذا الحساب. اتصل وسجّل الدخول، ثم افتح النسخة المحلية لتحديث نطاقها قبل استخدامها دون اتصال.');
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

  async #record(index, generation, replacement = null, expected = null, fingerprint = null, refresh = null) {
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
        const authorityReq=store.get('authority:'+index);
        const req = store.get(index);
        req.onsuccess = () => {
          try {
            this.#check(generation);
            const record=req.result,authority=authorityReq.result;
            result = {record,authority};
            if (!replacement) return;
            if ((expected === null && record) || (expected !== null && record?.revision !== expected))
              throw new Error('تغيرت النسخة المحلية أو أنها موجودة مسبقًا. افتحها من جديد.');
            const verifiedRefresh=refresh&&authority&&refresh.fingerprint===authority.fingerprint&&refresh.version===authority.version;
            if(authority&&(fingerprint!==authority.fingerprint||authority.requires_refresh&&!verifiedRefresh))throw authorityError();
            store.put({...replacement,authority_fingerprint:fingerprint});
            if(authority?.requires_refresh)store.put({...authority,requires_refresh:false});
          } catch (error) { failure = error; tx.abort(); }
        };
      });
    } finally { db.close(); }
  }

  async noteVerifiedSession(session){
    const username=normalizedUser(session.user?.username),index=await accountIndex(username);
    const fingerprint=await authorityFingerprint(session.user,session.farms),generation=this.#generation;
    const db=await openDatabase();
    try{
      this.#check(generation);
      return await new Promise((resolve,reject)=>{
        const tx=db.transaction(STORE,'readwrite',{durability:'strict'}),store=tx.objectStore(STORE);
        this.#transactions.add(tx);let result,failure;
        tx.oncomplete=()=>{this.#transactions.delete(tx);resolve(result);};
        tx.onabort=()=>{this.#transactions.delete(tx);reject(failure||tx.error||authorityError());};
        const authorityReq=store.get('authority:'+index),recordReq=store.get(index);
        recordReq.onsuccess=()=>{
          try{
            this.#check(generation);
            const prior=authorityReq.result,record=recordReq.result;
            const changed=Boolean(prior&&prior.fingerprint!==fingerprint);
            const version=prior?(changed?prior.version+1:prior.version):1;
            if(!Number.isSafeInteger(version)||version<1)throw authorityError();
            const requires_refresh=Boolean(prior?.requires_refresh||(record&&record.authority_fingerprint!==fingerprint));
            store.put({index:'authority:'+index,fingerprint,version,requires_refresh});
            result={index,fingerprint,version,changed,actor:session.user.id,tenant:session.user.tenant_id};
          }catch(error){failure=error;tx.abort();}
        };
      });
    }finally{db.close();}
  }

  async setup(username, passphrase, snapshot) {
    const normalized = normalizedUser(username);
    const bytes = checkedSnapshot(snapshot, normalized);
    const fingerprint=await authorityFingerprint(snapshot.verifiedUser,snapshot.farms);
    const {id:actor, tenant_id:tenant} = snapshot.verifiedUser;
    this.lock();
    const generation = this.#generation;
    const index = await accountIndex(normalized);
    const salt = crypto.getRandomValues(new Uint8Array(16));
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const key = await keyFrom(passphrase, salt);
    const ciphertext = await crypto.subtle.encrypt(algorithm(index, iv, 1), key, bytes);
    await this.#record(index, generation, {index,salt,iv,ciphertext,revision:1},null,fingerprint);
    this.#check(generation);
    this.#active = {index, salt, key, revision:1, username:normalized, actor, tenant};
  }

  async unlock(username, passphrase) {
    return this.#unlock(username,passphrase);
  }

  async unlockVerified(session,passphrase){
    const refresh=await this.noteVerifiedSession(session);
    return this.#unlock(session.user.username,passphrase,refresh);
  }

  async #unlock(username, passphrase, refresh=null) {
    this.lock();
    const generation = this.#generation;
    const normalized = normalizedUser(username);
    const index = await accountIndex(normalized);
    const {record:stored,authority} = await this.#record(index, generation);
    const verifiedRefresh=refresh&&refresh.index===index&&authority&&refresh.fingerprint===authority.fingerprint&&refresh.version===authority.version;
    if(authority&&(authority.requires_refresh||stored?.authority_fingerprint!==authority.fingerprint)&&!verifiedRefresh)throw authorityError();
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
      if(refresh&&(snapshot.verifiedUser.id!==refresh.actor||snapshot.verifiedUser.tenant_id!==refresh.tenant))throw unlockError();
    } catch { throw unlockError(); }
    const latest=await this.#record(index,generation);
    const latestRefresh=refresh&&latest.authority&&refresh.fingerprint===latest.authority.fingerprint&&refresh.version===latest.authority.version;
    if(latest.record?.revision!==stored.revision)throw new Error('تغيرت النسخة المحلية أثناء فتحها. افتحها من جديد.');
    if(latest.authority&&(latest.authority.requires_refresh||stored.authority_fingerprint!==latest.authority.fingerprint)&&!latestRefresh)throw authorityError();
    this.#check(generation);
    this.#active = {index, salt:stored.salt, key, revision:stored.revision,
      username:normalized, actor:snapshot.verifiedUser.id, tenant:snapshot.verifiedUser.tenant_id,refresh};
    return snapshot;
  }

  async save(snapshot) {
    const active = this.#active;
    if (!active) throw new Error('افتح النسخة المحلية قبل تحديثها.');
    const generation = this.#generation;
    const bytes = checkedSnapshot(snapshot, active.username, active);
    const fingerprint=await authorityFingerprint(snapshot.verifiedUser,snapshot.farms);
    const write = this.#writes.then(async () => {
      this.#check(generation);
      const iv = crypto.getRandomValues(new Uint8Array(12));
      const revision = active.revision + 1;
      const ciphertext = await crypto.subtle.encrypt(algorithm(active.index, iv, revision), active.key, bytes);
      await this.#record(active.index, generation, {index:active.index,salt:active.salt,iv,ciphertext,revision}, active.revision,fingerprint,active.refresh);
      this.#check(generation);
      active.revision = revision;
      active.refresh = null;
    });
    this.#writes = write.catch(() => {});
    return write;
  }
}

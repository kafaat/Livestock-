/** Durable operation intents. No session credentials or bearer tokens are stored. */
import { IntentConflictError } from './intent.mjs';

export class OfflineStorageError extends Error {
  constructor(cause) { super('تعذر حفظ الطلب على هذا الجهاز. لم يُرسل الطلب؛ راجع مساحة المتصفح وإعدادات التخزين.'); this.name='OfflineStorageError'; this.cause=cause; }
}

export const accountKey = user => JSON.stringify([user.tenant_id,user.id]);
export const durableScope = (user,farm) => JSON.stringify([user.tenant_id,user.id,farm]);
const address = (scope,slot) => JSON.stringify([scope,slot]);
const freezeIntent = value => Object.freeze({...value,summary:Object.freeze(value.summary.map(pair=>Object.freeze([...pair])))});

function safePayload(value) {
  if (!value || typeof value!=='object') return;
  for (const [key,item] of Object.entries(value)) {
    if (/^(password|access_token|refresh_token|csrf_token|authorization|cookie|client_secret)$/i.test(key)) throw new TypeError('Credentials cannot be queued');
    safePayload(item);
  }
}

export class DurableIntentLedger {
  constructor({databaseName='livestock-operations-v6',clock=()=>Date.now(),onChange=()=>{}}={}) {
    this.databaseName=databaseName;this.clock=clock;this.onChange=onChange;
    this.tab=crypto.randomUUID();this.entries=new Map();this.owner=null;this.database=null;
    this.channel=typeof BroadcastChannel==='function'?new BroadcastChannel(databaseName):null;
    if(this.channel)this.channel.onmessage=()=>this.refresh().then(()=>this.onChange()).catch(()=>{});
  }

  async open() {
    if(this.database)return this.database;
    try {
      this.database=await new Promise((resolve,reject)=>{
        const request=indexedDB.open(this.databaseName,2);
        request.onupgradeneeded=()=>{
          const store=request.result.objectStoreNames.contains('operations')?request.transaction.objectStore('operations'):request.result.createObjectStore('operations',{keyPath:'address'});
          if(!store.indexNames.contains('owner'))store.createIndex('owner','owner');
        };
        request.onerror=()=>reject(request.error);
        request.onblocked=()=>reject(new Error('Database upgrade blocked'));
        request.onsuccess=()=>{const db=request.result;db.onversionchange=()=>{db.close();this.database=null;};resolve(db);};
      });
      return this.database;
    }catch(error){throw new OfflineStorageError(error);}
  }

  async transaction(mode,work) {
    const db=await this.open();
    return new Promise((resolve,reject)=>{
      let tx,result,failure;
      try {tx=db.transaction('operations',mode,{durability:mode==='readwrite'?'strict':'default'});}
      catch(error){reject(new OfflineStorageError(error));return;}
      tx.oncomplete=()=>resolve(result);
      tx.onabort=()=>reject(failure||new OfflineStorageError(tx.error));
      tx.onerror=()=>{ /* abort is the authoritative failed commit */ };
      try {work(tx.objectStore('operations'),value=>{result=value;},error=>{failure=error;tx.abort();});}
      catch(error){failure=error;tx.abort();}
    });
  }

  async activate(user) {
    if(!user||![user.id,user.tenant_id].every(v=>typeof v==='string'&&v.length>0&&v.length<=128))throw new TypeError('Verified account identity is required');
    this.owner=accountKey(user);await this.refresh();
  }
  deactivate(){this.owner=null;this.entries.clear();}

  async refresh(){
    const owner=this.owner;if(!owner){this.entries.clear();return;}
    const rows=await this.transaction('readonly',(store,done)=>{const r=store.index('owner').getAll(owner);r.onsuccess=()=>done(r.result);});
    if(this.owner!==owner)return;
    const next=new Map();
    for(const row of rows){
      if(row.owner!==owner||['complete','abandoned'].includes(row.state))continue;
      const old=this.entries.get(row.address);
      next.set(row.address,{...row,intent:old?.intent.key===row.intent.key?old.intent:freezeIntent(row.intent),retired:false});
    }
    this.entries=next;
  }

  async changed(){await this.refresh();this.channel?.postMessage({changed:true});this.onChange();}
  assertScope(scope){const parts=JSON.parse(scope);if(parts.length!==3||JSON.stringify(parts.slice(0,2))!==this.owner)throw new IntentConflictError();return parts;}

  async prepare(scope,slot,path,payload,label,summary=[],options={}){
    const [, ,farm]=this.assertScope(scope);
    if(!path.startsWith(`/api/farms/${encodeURIComponent(farm)}/`)||/[\\\r\n]/.test(path)||/%2f|%5c|\.\./i.test(path))throw new TypeError('Operation path differs from its farm scope');
    safePayload(payload);
    const body=JSON.stringify(payload);
    if(new TextEncoder().encode(body).length>3*1024*1024)throw new TypeError('Queued payload exceeds the request limit');
    const receiptKind=options.receiptKind||'entity';
    if(!['entity','batch','delivery'].includes(receiptKind))throw new TypeError('Unknown receipt contract');
    const key=crypto.randomUUID();const action=slot;slot=slot+'#'+key;
    const intent=freezeIntent({scope,slot,action,path,key,body,label,receiptKind,
      summary:summary.map(([key,value])=>[String(key),String(value)])});
    const row={address:address(scope,slot),owner:this.owner,intent,state:'ready',retrying:false,created_at:this.clock(),lease_owner:null,lease_until:0};
    await this.transaction('readwrite',(store,done,fail)=>{
      const r=store.index('owner').getAll(row.owner);r.onsuccess=()=>{
        if(this.owner!==row.owner||r.result.some(previous=>previous.intent.scope===scope&&(previous.intent.action||previous.intent.slot)===action
            &&!['ready','complete','abandoned'].includes(previous.state))){fail(new IntentConflictError());return;}
        store.put(row);done(intent);
      };
    });
    await this.changed();return this.get(scope,slot).intent;
  }

  async change(intent,apply){
    this.assertScope(intent.scope);
    await this.transaction('readwrite',(store,done,fail)=>{
      const r=store.get(address(intent.scope,intent.slot));
      r.onsuccess=()=>{
        const row=r.result;
        try{
          if(!row||row.owner!==this.owner||row.intent.key!==intent.key||row.intent.body!==intent.body||['complete','abandoned'].includes(row.state))throw new IntentConflictError();
          apply(row);store.put(row);done(row);
        }catch(error){fail(error);}
      };
    });
    await this.changed();
  }

  async start(intent,currentScope){
    if(intent.scope!==currentScope)throw new IntentConflictError();
    await this.change(intent,row=>{
      if(row.state==='sending'&&row.lease_until>this.clock())throw new IntentConflictError();
      row.retrying=row.state!=='ready';row.state='sending';row.lease_owner=this.tab;row.lease_until=this.clock()+45000;
    });
  }
  async uncertain(intent){await this.change(intent,row=>{if(row.lease_owner!==this.tab)throw new IntentConflictError();row.state='uncertain';row.lease_until=0;});}
  async conflict(intent,{code,message}={}){await this.change(intent,row=>{
    if(row.lease_owner!==this.tab)throw new IntentConflictError();
    row.state='conflict';row.lease_until=0;
    row.conflict={code:typeof code==='string'&&/^[A-Za-z0-9._:-]{1,80}$/.test(code)?code:'conflict',
      message:typeof message==='string'?message.slice(0,800):''};
  });}
  async defer(intent){await this.change(intent,row=>{if(row.lease_owner!==this.tab)throw new IntentConflictError();row.state=row.retrying?'uncertain':'ready';row.lease_until=0;});}
  async complete(intent,receipt={}){await this.change(intent,row=>{
    if(row.lease_owner!==this.tab)throw new IntentConflictError();
    row.state='complete';row.receipt_id=typeof receipt.id==='string'?receipt.id:null;
    row.completed_at=this.clock();row.lease_until=0;
    row.intent={...row.intent,body:'',summary:[],label:''};
  });}
  async reject(intent){await this.change(intent,row=>{
    if(row.lease_owner!==this.tab)throw new IntentConflictError();
    row.state=row.retrying?'uncertain':'abandoned';row.rejected_at=this.clock();row.lease_until=0;
    if(row.state==='abandoned')row.intent={...row.intent,body:'',summary:[],label:''};
  });}
  async cancel(intent){await this.change(intent,row=>{
    if(row.state==='sending'&&row.lease_until>this.clock())throw new IntentConflictError();
    row.state='abandoned';row.abandoned_at=this.clock();row.lease_until=0;
    row.intent={...row.intent,body:'',summary:[],label:''};
  });}
  get(scope,slot){return this.entries.get(address(scope,slot))||this.list(scope).find(row=>row.intent.action===slot&&row.state!=='ready');}
  list(scope){return [...this.entries.values()].filter(row=>row.intent.scope===scope);}
  all(){return [...this.entries.values()];}
  hasPending(){return this.entries.size>0;}
  close(){this.channel?.close();this.database?.close();this.database=null;}
}

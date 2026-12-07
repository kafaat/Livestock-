/* Cache the public application shell only. Authenticated API data never enters CacheStorage. */
const VERSION='livestock-shell-v9-20261207-a';
const ASSETS=['/','/static/app.mjs','/static/api.mjs','/static/intent.mjs','/static/offline.mjs',
  '/static/read-vault.mjs','/static/read-policy.mjs','/static/read-options.mjs','/static/read-queries.mjs','/static/serialization.mjs','/static/ui.mjs','/static/forms.mjs','/static/views.mjs',
  '/static/workbench.mjs','/static/core-catalog.mjs','/static/operations-catalog.mjs','/static/completion-catalog.mjs','/static/continuation-catalog.mjs','/static/styles.css','/static/icon.svg'];
self.addEventListener('install',event=>event.waitUntil((async()=>{
  const cache=await caches.open(VERSION);
  for(const path of ASSETS){const response=await fetch(path,{credentials:'omit',cache:'no-store'});if(!response.ok)throw new Error('Public shell incomplete');await cache.put(path,response);}
  await self.skipWaiting();
})()));
self.addEventListener('activate',event=>event.waitUntil((async()=>{
  for(const name of await caches.keys())if(name.startsWith('livestock-shell-')&&name!==VERSION)await caches.delete(name);
  await self.clients.claim();
})()));
self.addEventListener('fetch',event=>{
  const request=event.request,url=new URL(request.url);
  if(request.method!=='GET'||url.origin!==self.location.origin||url.search||!ASSETS.includes(url.pathname))return;
  event.respondWith((async()=>{
    const cache=await caches.open(VERSION);
    try{const response=await fetch(request);if(response.ok)await cache.put(url.pathname,response.clone());return response;}
    catch(error){const saved=await cache.match(url.pathname);if(saved)return saved;throw error;}
  })());
});

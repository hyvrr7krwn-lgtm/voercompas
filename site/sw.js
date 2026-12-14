const PREFIX='voerkompas-';
const CACHE=PREFIX+'pwa-v13';
const CORE=['./','./index.html','./manifest.webmanifest','./icon-180.png','./icon-192.png','./icon-512.png','./catalogus.json'];
self.addEventListener('install',event=>event.waitUntil(caches.open(CACHE).then(cache=>cache.addAll(CORE)).then(()=>self.skipWaiting())));
self.addEventListener('activate',event=>event.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith(PREFIX)&&k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));
self.addEventListener('fetch',event=>{
 const req=event.request,u=new URL(req.url);if(req.method!=='GET'||u.origin!==self.location.origin||!u.href.startsWith(self.registration.scope))return;
 const catalog=u.pathname.endsWith('/catalogus.json'),nav=req.mode==='navigate';
 if(catalog||nav){event.respondWith((async()=>{const cache=await caches.open(CACHE);try{const response=await fetch(req);if(!response.ok)throw Error('HTTP '+response.status);await cache.put(nav?'./index.html':'./catalogus.json',response.clone());return response;}catch(err){const saved=await cache.match(nav?'./index.html':'./catalogus.json');if(!saved)return new Response('Offline',{status:503});if(catalog){const headers=new Headers(saved.headers);headers.set('X-VoerKompas-Offline','1');return new Response(await saved.blob(),{status:200,headers});}return saved;}})());return;}
 event.respondWith(caches.open(CACHE).then(async cache=>(await cache.match(req))||fetch(req)));
});
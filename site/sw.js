const PREFIX='voerkompas-';
const CACHE=PREFIX+'pwa-v16';
const CORE=['./','./index.html','./manifest.webmanifest','./icon-180.png','./icon-192.png','./icon-512.png','./catalogus.json','./recalls.json'];
self.addEventListener('install',event=>event.waitUntil(caches.open(CACHE).then(cache=>cache.addAll(CORE)).then(()=>self.skipWaiting())));
self.addEventListener('activate',event=>event.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith(PREFIX)&&k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));
self.addEventListener('fetch',event=>{
 const req=event.request,u=new URL(req.url);if(req.method!=='GET'||u.origin!==self.location.origin||!u.href.startsWith(self.registration.scope))return;
 const catalog=u.pathname.endsWith('/catalogus.json'),recalls=u.pathname.endsWith('/recalls.json'),nav=req.mode==='navigate',data=catalog||recalls,key=nav?'./index.html':recalls?'./recalls.json':'./catalogus.json';
 if(data||nav){event.respondWith((async()=>{const cache=await caches.open(CACHE);try{const response=await fetch(req);if(!response.ok)throw Error('HTTP '+response.status);await cache.put(key,response.clone());return response;}catch(err){const saved=await cache.match(key);if(!saved)return new Response('Offline',{status:503});if(data){const headers=new Headers(saved.headers);headers.set('X-VoerKompas-Offline','1');return new Response(await saved.blob(),{status:200,headers});}return saved;}})());return;}
 event.respondWith(caches.open(CACHE).then(async cache=>(await cache.match(req))||fetch(req)));
});

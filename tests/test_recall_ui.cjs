/* Offline tests for the actual inline recall code and service worker, using small DOM/cache doubles. */
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const html=fs.readFileSync(path.join(__dirname,'../site/index.html'),'utf8');
const sw=fs.readFileSync(path.join(__dirname,'../site/sw.js'),'utf8');
const snapshot=JSON.parse(fs.readFileSync(path.join(__dirname,'recalls_snapshot.json'),'utf8'));
const recallCode=html.slice(html.indexOf('const recallSeed='),html.indexOf('async function syncRecalls('));
const storageCode=html.slice(html.indexOf('function load(key,fallback)'),html.indexOf('let custom=load('));

function setup(saved=new Map(),storageFailure=false){
 class Element{
  constructor(tag='div'){this.tag=tag;this.children=[];this.events={};this.textContent='';this.hidden=false;this.open=false;}
  append(...children){this.children.push(...children);}
  replaceChildren(...children){this.children=[...children];}
  addEventListener(name,fn){this.events[name]=fn;}
  click(){this.events.click?.();}
 }
 const elements=new Map();
 const $=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
 const localStorage={getItem:k=>saved.get(k)??null,setItem:(k,v)=>{if(storageFailure)throw Error('disabled');saved.set(k,v);}};
 const context=vm.createContext({document:{createElement:tag=>new Element(tag)},$,localStorage,snapshot,console});
 vm.runInContext(storageCode+'\n'+recallCode,context);
 const run=code=>vm.runInContext(code,context);
 const alert={id:'scan-test-only',brands:['Renske'],title:'FICTIEF – test',source:'Fictieve test',url:'https://example.test/notice',details:'Fictieve testmelding; geen echt product.',confirmed:false,firstSeen:'2026-12-26'};
 context.sample=alert;
 run('recallData=combineRecalls(snapshot);renderRecalls()');
 return {run,$,saved,context,alert};
}

test('marking KIVO read hides general alert but keeps its record and product warning',()=>{
 const {run,$}=setup();
 assert.equal($('recalllist').children[0].tag,'div');
 const card=$('recalllist').children[0];
 card.children.at(-1).click();
 assert.match($('recalllist').children[0].textContent,/Geen ongelezen/);
 assert.equal($('readrecalldetails').hidden,false);
 assert.equal($('readrecalllist').children.length,1);
 assert.equal(run("recallData.alerts.length"),1);
 assert.equal(run("recallsForBrand({b:'KIVO'}).length"),1);
 assert.ok(html.includes('notice.textContent=KIVO_RECALL'));
});
test('read state survives a fresh app instance and unchanged refresh',()=>{
 const first=setup();
 first.run('setRecallRead(recallData.alerts);renderRecalls()');
 const second=setup(first.saved);
 assert.match(second.$('recalllist').children[0].textContent,/Geen ongelezen/);
 second.run('recallData=combineRecalls({...snapshot,checked:"2026-12-27T00:00:00Z",alerts:snapshot.alerts.map(a=>({...a,lastSeen:"2026-12-27"}))});renderRecalls()');
 assert.match(second.$('recalllist').children[0].textContent,/Geen ongelezen/);
});
test('new ID is shown without resurfacing a read alert',()=>{
 const {run,$}=setup();
 run('setRecallRead(recallData.alerts);recallData=combineRecalls({...snapshot,alerts:[...snapshot.alerts,sample]});renderRecalls()');
 assert.equal($('recalllist').children.length,1);
 assert.match($('recalllist').children[0].children[1].textContent,/FICTIEF/);
 assert.equal($('readrecalllist').children.length,1);
});
test('material update reappears; routine lastSeen does not',()=>{
 const {run,$}=setup();
 run('recallData=combineRecalls({...snapshot,alerts:[...snapshot.alerts,sample]});setRecallRead(recallData.alerts);recallData=combineRecalls({...snapshot,alerts:[{...sample,lastSeen:"2026-12-27"}]});renderRecalls()');
 assert.match($('recalllist').children[0].textContent,/Geen ongelezen/);
 run('recallData=combineRecalls({...snapshot,alerts:[{...sample,details:"Fictieve bijgewerkte batchinformatie"}]});renderRecalls()');
 assert.equal($('recalllist').children.length,1);
 assert.match($('recalllist').children[0].children[2].textContent,/bijgewerkte batchinformatie/);
});
test('history allows undo, and disabled storage gives honest session-only feedback',()=>{
 const {run,$}=setup(new Map(),true);
 run('setRecallRead(recallData.alerts);renderRecalls()');
 assert.match($('recallreadstatus').textContent,/alleen voor deze sessie/);
 $('readrecalllist').children[0].children.at(-1).click();
 assert.equal($('readrecalldetails').hidden,true);
 assert.equal($('recalllist').children[0].tag,'div');
});
test('foreign possible alerts keep full warning and mark-read does not alter source count',()=>{
 const {run,$}=setup();
 run('recallData=combineRecalls({...snapshot,alerts:[...snapshot.alerts,sample]});setRecallRead([sample]);renderRecalls()');
 assert.match($('recallstatus').textContent,/22\/25 merkbronnen bereikbaar/);
 assert.match($('recallstatus').textContent,/controle is onvolledig/);
 assert.equal(run('recallData.alerts.length'),2);
});
test('service worker still serves offline cached recalls and flags offline status',async()=>{
 const handlers={};
 const cache={match:async key=>key==='./recalls.json'?new Response(JSON.stringify(snapshot),{headers:{'Content-Type':'application/json'}}):null};
 const context=vm.createContext({self:{location:{origin:'https://example.test'},registration:{scope:'https://example.test/'},addEventListener:(name,fn)=>handlers[name]=fn},caches:{open:async()=>cache},fetch:async()=>{throw Error('offline');},URL,Response,Headers});
 vm.runInContext(sw,context);
 let result;
 handlers.fetch({request:{method:'GET',url:'https://example.test/recalls.json?v=1',mode:'cors'},respondWith:p=>result=p});
 const response=await result;
 assert.equal(response.status,200);
 assert.equal(response.headers.get('X-VoerKompas-Offline'),'1');
 assert.equal((await response.json()).alerts[0].id,'kivo-2026-260921');
 assert.match(sw,/pwa-v16/);
});

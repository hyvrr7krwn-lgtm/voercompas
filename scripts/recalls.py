"""Daily best-effort public recall monitoring; never infer that a product is safe.
Known notices are retained for manual review. Newly detected notices are leads, not verified recalls.
"""
import json, re, hashlib, unicodedata, time, sys
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
import requests
from bs4 import BeautifulSoup
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'site/recalls.json'
CFG = ROOT / 'scripts/recall_sources.json'
CAT = ROOT / 'site/catalogus.json'
AGENT = 'VoerKompasRecallMonitor/1.0'
NOTICE = re.compile(r'\b(?:terugroep\w*|terugroeping\w*|teruggeroepen|veiligheidswaarschuwing\w*|productwaarschuwing\w*|recall(?:s|ed|ing)?|rappel(?:s)?|rückruf\w*|safety (?:alert|notice|warning))\b', re.I)
PET = re.compile(r'\b(?:hondenvoer|hondenvoeding|diervoeder\w*|huisdierenvoeding|kattenvoer|pet ?food|dog food|cat food|raw dog|pet feed|tierfutter|hundefutter|aliments? pour (?:chiens|animaux))\b', re.I)
EVIDENCE = re.compile(r'\b(?:batch(?:es)?|lots?|lotnummer|tht|houdbaarheidsdatum|best before|expiry|salmonella|listeria|contaminat\w*|verontreinig\w*|niet gebruiken|niet voeren|do not (?:use|feed|consume)|return (?:it|the product)|breng.{0,30}terug|rückgabe|ne pas utiliser)\b', re.I)
ALIASES = {'Hill’s': ['Hills', "Hill's", 'Hill’s Science Plan'], 'Prins':['Prins Petfoods'], 'Purina Pro Plan':['Purina','Pro Plan'], 'BARFmenu':['BARF menu','Tinlo'], 'Edgard & Cooper':['Edgard and Cooper'], 'Natural Fresh Meat':['Natural Fresh Meat'], 'Opti Life':['Optilife'], 'Raw4Dogs':['Raw 4 Dogs']}
KNOWN_KIVO_ID = 'kivo-2026-260921'

def norm(s):
    s = unicodedata.normalize('NFKD', s.casefold()).replace('’',"'")
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return re.sub(r'[^a-z0-9]+',' ',s).strip()

def brand_matches(text, brands):
    value = ' '+norm(text)+' '
    return [b for b in brands if any(' '+norm(a)+' ' in value for a in [b]+ALIASES.get(b,[]))]

def host(url):
    return (urlsplit(url).hostname or '').lower().removeprefix('www.')

def same_site(url, origin):
    a,b=host(url),host(origin)
    return bool(a and b and (a==b or a.endswith('.'+b) or b.endswith('.'+a)))

def get_page(url, session, robots):
    if urlsplit(url).scheme!='https': raise ValueError('Alleen HTTPS')
    origin = urlsplit(url).scheme+'://'+urlsplit(url).netloc
    if origin not in robots:
        response=session.get(origin+'/robots.txt',timeout=12)
        if response.status_code==404: robots[origin]=None
        else:
            response.raise_for_status()
            parser=RobotFileParser();parser.parse(response.text.splitlines());robots[origin]=parser
    parser=robots[origin]
    if parser and not parser.can_fetch(AGENT,url): raise ValueError('robots.txt staat ophalen niet toe')
    time.sleep(.8)
    response=session.get(url,timeout=18)
    response.raise_for_status()
    if not same_site(response.url,url): raise ValueError('Onverwachte domeinverwijzing')
    if 'html' not in response.headers.get('Content-Type','').lower(): raise ValueError('Geen leesbare HTML')
    soup=BeautifulSoup(response.content,'html.parser')
    if len(soup.get_text(' ',strip=True))<100: raise ValueError('Geen bruikbare paginainhoud')
    return soup,response.url

def notice_links(soup, origin):
    links={}
    for link in soup.select('a[href]'):
        label=' '.join(link.get_text(' ',strip=True).split())
        url=urljoin(origin,link['href']).split('#')[0]
        if url==origin or not same_site(url,origin) or urlsplit(url).scheme!='https': continue
        if NOTICE.search(label) or NOTICE.search(urlsplit(url).path.replace('-',' ')):
            links.setdefault(url,label)
    # Specific recall titles first, navigation links second.
    return sorted(links.items(),key=lambda x: (not bool(PET.search(x[1])), -len(x[1])))

def scan(soup, url, brands, name, brand=None, day=''):
    """Only identify candidates with a recall phrase and concrete safety/batch/action evidence.
    Titles are deliberately generic; the authoritative detail remains at the source.
    """
    for tag in soup.select('script,style,noscript,nav,footer,header'): tag.decompose()
    main=soup.find('main') or soup.find('article') or soup.body or soup
    raw=' '.join(main.get_text(' ',strip=True).split())
    # Examine nearby language, not disconnected references elsewhere on a page.
    results={}
    for m in NOTICE.finditer(raw):
        chunk=raw[max(0,m.start()-120):min(len(raw),m.end()+1000)]
        if not EVIDENCE.search(chunk): continue
        matched=[brand] if brand else brand_matches(chunk,brands)
        if not matched and not brand: matched=brand_matches(raw[:700],brands)
        if not matched or (not brand and not PET.search(raw)): continue
        # The manually verified KIVO batch is already included with exact details.
        if matched==['KIVO'] and '260921' in chunk: continue
        batch_codes=re.findall(r'\b(?:batch|lot(?:nummer)?|tht)\s*[:#]?\s*([A-Z0-9][A-Z0-9./-]{3,30})',chunk,re.I)
        # Multiple distinct notices on a home page are grouped as one lead per brand and source.
        key=hashlib.sha256((url+'|'+'|'.join(sorted(matched))).encode()).hexdigest()[:20]
        results[key]=dict(id='scan-'+key,brands=matched,title='Mogelijke terugroepmelding: '+', '.join(matched),source=name,url=url,firstSeen=day,confirmed=False,details='Open de bron en controleer productnaam, batch en houdbaarheid. Gebruik een betrokken batch niet; volg het officiële advies.')
    return list(results.values())

def check_source(name,url,brands,day,brand=None):
    results=[];status={'name':name,'url':url,'brand':brand,'state':'failed','pages':0}
    try:
        with requests.Session() as session:
            session.headers['User-Agent']=AGENT
            robots={}
            soup,final=get_page(url,session,robots)
            status['pages']+=1
            links=notice_links(soup,final)
            results.extend(scan(soup,final,brands,name,brand,day))
            # The NVWA complete listing is JS-rendered; do not claim complete coverage.
            limit=5 if brand else 20
            failed=0
            for link,label in links[:limit]:
                if link.lower().endswith('.pdf'):
                    # PDF contents are not inferred. Label strongly points to a recall only if specific.
                    matched=[brand] if brand else brand_matches(label,brands)
                    if matched and NOTICE.search(label) and len(label)>35:
                        key=hashlib.sha256((link+'|'+'|'.join(sorted(matched))).encode()).hexdigest()[:20]
                        results.append(dict(id='scan-'+key,brands=matched,title='Mogelijke terugroepmelding: '+', '.join(matched),source=name,url=link,firstSeen=day,confirmed=False,details='Open het brondocument en controleer product, batch en houdbaarheid.'))
                    failed+=1
                    continue
                try:
                    page,dest=get_page(link,session,robots)
                    status['pages']+=1
                    results.extend(scan(page,dest,brands,name,brand,day))
                except Exception:
                    failed+=1
            # A homepage check is limited even when it succeeds; sources can omit or hide notices.
            status['state']='limited' if failed or not brand or len(links)>limit else 'ok'
            status['note']=('Openbare pagina’s bekeken; niet alle mogelijke meldingen zijn gegarandeerd zichtbaar.' if brand else 'Alleen de online uitleesbare meldingen; volledig overzicht mogelijk niet beschikbaar.')
            if failed: status['note']+=' '+str(failed)+' vervolgpagina’s niet uitleesbaar.'
            if len(links)>limit: status['note']+=' Meer links dan de dagelijkse limiet.'
    except Exception as e:
        status['note']='Bron niet uitleesbaar: '+str(e)[:140]
    return status,results

def main():
    cfg=json.loads(CFG.read_text(encoding='utf-8'))
    catalog=json.loads(CAT.read_text(encoding='utf-8'))
    brands=sorted({p['b'] for p in catalog['products']})
    old=json.loads(OUT.read_text(encoding='utf-8'))
    now=datetime.now(timezone.utc).isoformat(); day=now[:10]
    jobs=[(name,url,None) for name,url in cfg['authorities'].items()]
    jobs.extend((b,cfg['brands'][b],b) for b in brands if b in cfg['brands'])
    statuses=[]; new=[]
    # Independent sessions, bounded concurrency and timeouts. Never erase an alert if a site fails.
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures=[pool.submit(check_source,name,url,brands,day,brand) for name,url,brand in jobs]
        for future in futures:
            status,alerts=future.result()
            statuses.append(status);new.extend(alerts)
    for b in brands:
        if b not in cfg['brands']:
            statuses.append(dict(name=b,brand=b,url='',state='failed',pages=0,note='Geen specifieke merkbron ingesteld; algemene waarschuwingen worden wel op deze merknaam gecontroleerd.'))
    previous={a['id']:a for a in old.get('alerts',[])}
    for a in new:
        if a['id'] not in previous: previous[a['id']]=a
        elif not previous[a['id']].get('confirmed'): previous[a['id']]['lastSeen']=day
    alerts=sorted(previous.values(),key=lambda a:(a.get('confirmed',False),a.get('firstSeen','')),reverse=True)
    data=dict(schema=1,checked=now,brands=brands,sources=statuses,alerts=alerts)
    tmp=OUT.with_suffix('.tmp');tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');tmp.replace(OUT)
    print(f'{len(brands)} catalogusmerken; {sum(s["state"]!="failed" for s in statuses)}/{len(statuses)} bronnen bereikbaar; {len(alerts)} bewaarde meldingen.')

if __name__=='__main__': main()

"""Daily best-effort public recall monitoring; never infer that a product is safe.
Known notices are retained for manual review. Newly detected notices are leads, not verified recalls.
Run without arguments as before; --offline leaves the existing JSON byte-for-byte unchanged.
"""
import argparse
import hashlib
import json
import re
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlencode, unquote, urldefrag

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'site/recalls.json'
CFG = ROOT / 'scripts/recall_sources.json'
CAT = ROOT / 'site/catalogus.json'
AGENT = 'VoerKompasRecallMonitor/1.0'
NOTICE = re.compile(r'\b(?:terugroep\w*|teruggeroepen|veiligheidswaarschuwing\w*|productwaarschuwing\w*|recall(?:s|ed|ing)?|rappels?|rückruf\w*|safety (?:alert|notice|warning))\b', re.I)
PET = re.compile(r'\b(?:hondenvoer\w*|hondenvoeding|diervoeder\w*|dierenvoeding|huisdierenvoeding|kattenvoer\w*|kattenvoeding|pet ?food|dog food|cat food|raw dog|pet feed|dog treats?|cat treats?|tierfutter|hundefutter|aliments? pour (?:chiens|chats|animaux)|croquettes)\b', re.I)
EVIDENCE = re.compile(r'\b(?:batch(?:es)?|lots?|lotnummer|tht|houdbaarheidsdatum|best before|expiry|salmonella|listeria|contaminat\w*|verontreinig\w*|niet gebruiken|niet voeren|do not (?:use|feed|consume)|return (?:it|the product)|breng.{0,30}terug|rückgabe|ne pas utiliser|motif|risques?)\b', re.I)
ALIASES = {'Hill’s': ['Hills', "Hill's", 'Hill’s Science Plan', 'Hill’s Science Diet', 'Hill’s Pet Nutrition'], 'Prins':['Prins Petfoods', 'Verkade Veenendaal'], 'Purina Pro Plan':['Purina','Pro Plan'], 'BARFmenu':['BARF menu','Tinlo'], 'Edgard & Cooper':['Edgard and Cooper'], 'Natural Fresh Meat':['Natural Fresh Meat'], 'Opti Life':['Optilife'], 'Raw4Dogs':['Raw 4 Dogs']}
KNOWN_KIVO_ID = 'kivo-2026-260921'
MAX_BYTES = 8 * 1024 * 1024
MIN_DELAY = 1.0
CHALLENGE = re.compile(r'captcha|verify (?:that )?you are human|testing whether you are a human|please enable javascript to view the page content|your support id is|just a moment|access denied|request blocked', re.I)
HOST_LOCKS = {}
LAST_REQUEST = {}
LOCK = threading.Lock()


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


def valid_url(url):
    p = urlsplit(url)
    return p.scheme == 'https' and bool(p.hostname) and p.username is None and p.password is None and p.port in (None,443)


class Robots:
    """Parse common REP groups, longest Allow/Disallow rules, * and terminal $.
    Applies longest matching agent group and honors crawl-delay when present.
    Unknown/invalid robots responses fail closed before any content request.
    """
    def __init__(self, content):
        groups = []
        agents, rules, delays = [], [], []
        saw_directive = False
        for line in content.splitlines():
            line = line.split('#',1)[0].strip()
            if ':' not in line:
                continue
            field, value = (s.strip() for s in line.split(':',1))
            field = field.lower()
            if field == 'user-agent':
                if agents and saw_directive:
                    groups.append((agents,rules,delays))
                    agents,rules,delays = [],[],[]
                    saw_directive = False
                if value:
                    agents.append(value.lower())
            elif agents and field in ('allow','disallow','crawl-delay'):
                saw_directive = True
                if field == 'crawl-delay':
                    try:
                        delay=float(value)
                        if 0 <= delay <= 300: delays.append(delay)
                        else: raise ValueError('Ongeldige crawl-delay')
                    except ValueError:
                        raise ValueError('Ongeldige crawl-delay in robots.txt')
                elif value:
                    rules.append((field=='allow',value))
        if agents: groups.append((agents,rules,delays))
        token=AGENT.split('/')[0].lower()
        chosen=[(max((len(a) if a!='*' else 0 for a in a_list if a=='*' or a in token), default=-1),rules,delays) for a_list,rules,delays in groups]
        best=max((x[0] for x in chosen),default=-1)
        self.rules=[r for rank,rs,_ in chosen if rank==best and rank>=0 for r in rs]
        self.delay=max([MIN_DELAY]+[d for rank,_,ds in chosen if rank==best and rank>=0 for d in ds])

    def can_fetch(self,url):
        parsed=urlsplit(url)
        path=unquote(parsed.path or '/')+('?' + unquote(parsed.query) if parsed.query else '')
        matches=[]
        for allow,pattern in self.rules:
            pattern=unquote(pattern)
            anchor=pattern.endswith('$')
            base=pattern[:-1] if anchor else pattern
            expr='^'+'.*'.join(re.escape(part) for part in base.split('*'))+('$' if anchor else '')
            if re.search(expr,path):
                matches.append((len(base.replace('*','')),allow))
        return max(matches,default=(0,True))[1]


def request_once(session,url,delay=MIN_DELAY):
    """No automatic redirects. Per-host rate limit across concurrent source jobs."""
    key=host(url)
    with LOCK:
        lock=HOST_LOCKS.setdefault(key,threading.Lock())
    with lock:
        elapsed=time.monotonic()-LAST_REQUEST.get(key,-1e9)
        time.sleep(max(0,delay-elapsed))
        try:
            with session.get(url,timeout=(8,18),allow_redirects=False,stream=True) as response:
                if response.is_redirect:
                    return response.status_code,response.headers,b''
                if response.status_code==404:
                    return 404,response.headers,b''
                response.raise_for_status()
                if not 200 <= response.status_code < 300:
                    raise ValueError('Onverwachte HTTP-status '+str(response.status_code))
                chunks=[]; total=0
                for chunk in response.iter_content(64*1024):
                    total+=len(chunk)
                    if total>MAX_BYTES: raise ValueError('Respons te groot')
                    chunks.append(chunk)
                return response.status_code,response.headers,b''.join(chunks)
        finally:
            LAST_REQUEST[key]=time.monotonic()


def policy(url,session,cache):
    p=urlsplit(url); origin=p.scheme+'://'+p.netloc
    if origin not in cache:
        # A redirect on robots must not silently open content access.
        status,headers,body=request_once(session,origin+'/robots.txt')
        if status==404:
            cache[origin]=Robots('')
        elif status!=200:
            raise ValueError('robots.txt HTTP '+str(status))
        elif 'html' in headers.get('Content-Type','').lower() or body.lstrip().startswith(b'<'):
            raise ValueError('robots.txt geen geldige tekst')
        else:
            content=body.decode('utf-8-sig',errors='strict')
            meaningful=[line.split('#',1)[0].strip() for line in content.splitlines() if line.split('#',1)[0].strip()]
            if meaningful and not any(re.match(r'(?i)^(user-agent|sitemap)\s*:',line) for line in meaningful):
                raise ValueError('robots.txt geen herkenbare regels')
            cache[origin]=Robots(content)
    return cache[origin]


def get_resource(url,session,robots):
    original=url
    for _ in range(6):
        if not valid_url(url) or not same_site(url,original):
            raise ValueError('Onverwachte of onveilige domeinverwijzing')
        rules=policy(url,session,robots)
        if not rules.can_fetch(url):
            raise ValueError('robots.txt staat ophalen niet toe')
        status,headers,body=request_once(session,url,rules.delay)
        if status in (301,302,303,307,308):
            dest=headers.get('Location')
            if not dest: raise ValueError('Redirect zonder bestemming')
            url=urldefrag(urljoin(url,dest))[0]
            continue
        if status==404: raise ValueError('HTTP 404')
        return headers,body,url
    raise ValueError('Te veel redirects')


def get_page(url,session,robots):
    headers,body,final=get_resource(url,session,robots)
    if 'html' not in headers.get('Content-Type','').lower():
        raise ValueError('Geen leesbare HTML')
    soup=BeautifulSoup(body,'html.parser')
    # Ignore scripts in readability checks, so a large JS shell is not a success.
    text=' '.join(soup.stripped_strings)
    if CHALLENGE.search((soup.title.get_text(' ',strip=True) if soup.title else '')+' '+text[:1500]):
        raise ValueError('Toegangsscherm/CAPTCHA; niet omzeild')
    main=soup.find('main') or soup.find('article') or soup.body or soup
    if len(main.get_text(' ',strip=True))<100:
        raise ValueError('Geen bruikbare paginainhoud')
    return soup,final


def safe_link(href,origin):
    url=urldefrag(urljoin(origin,href))[0]
    return url if valid_url(url) and same_site(url,origin) else None


def notice_links(soup, origin):
    links={}
    for link in soup.select('a[href]'):
        label=' '.join(link.get_text(' ',strip=True).split())
        url=safe_link(link['href'],origin)
        if not url or url==origin: continue
        if NOTICE.search(label) or NOTICE.search(unquote(urlsplit(url).path).replace('-',' ')):
            links.setdefault(url,label)
    return sorted(links.items(),key=lambda x: (not bool(PET.search(x[1])), -len(x[1])))


def lead(url,matched,name,day,territory=None,published=None):
    key=hashlib.sha256((url+'|'+'|'.join(sorted(matched))).encode()).hexdigest()[:20]
    details='Open de bron en controleer productnaam, batch en houdbaarheid. Gebruik een betrokken batch niet; volg het officiële advies.'
    if territory: details='Melding uit '+territory+'; verspreiding in Nederland/België niet vastgesteld. '+details
    result=dict(id='scan-'+key,brands=matched,title='Mogelijke terugroepmelding: '+', '.join(matched),source=name,url=url,firstSeen=day,confirmed=False,details=details)
    if published: result['published']=published
    return result


def scan(soup,url,brands,name,brand=None,day=''):
    # Do not accidentally pair evidence/brand from separate cards or navigation.
    for tag in soup.select('script,style,noscript,nav,footer,header'): tag.decompose()
    main=soup.find('main') or soup.find('article') or soup.body or soup
    raw=' '.join(main.get_text(' ',strip=True).split())
    results={}
    for m in NOTICE.finditer(raw):
        chunk=raw[max(0,m.start()-120):min(len(raw),m.end()+1000)]
        if not EVIDENCE.search(chunk): continue
        matched=[brand] if brand else brand_matches(chunk,brands)
        if not matched and not brand: matched=brand_matches(raw[:700],brands)
        if not matched or (not brand and not PET.search(raw)): continue
        if matched==['KIVO'] and '260921' in chunk: continue
        a=lead(url,matched,name,day)
        results[a['id']]=a
    return list(results.values())


def iso_day(value):
    if not isinstance(value,str): raise ValueError('Datum ontbreekt')
    return date.fromisoformat(value[:10])


def cutoff(day,days):
    return iso_day(day)-timedelta(days=days)


def fetch_details(links,session,robots,status,brands,name,brand,day,limit):
    results=[];failed=0
    unique={}
    for link,label in links:
        if link not in unique or len(label)>len(unique[link]): unique[link]=label
    links=list(unique.items())
    for url,label in links[:limit]:
        if urlsplit(url).path.lower().endswith('.pdf'):
            # No download or inference of PDF contents; retain original specific-link behavior.
            matched=[brand] if brand else brand_matches(label,brands)
            if matched and NOTICE.search(label) and len(label)>35:
                a=lead(url,matched,name,day);a['details']='Open het brondocument en controleer product, batch en houdbaarheid.'
                results.append(a)
            failed+=1
            continue
        try:
            page,dest=get_page(url,session,robots);status['pages']+=1
            results.extend(scan(page,dest,brands,name,brand,day))
        except Exception:
            failed+=1
    return results,failed,len(links)>limit


def html_source(spec,session,robots,status,brands,name,brand,day):
    results=[]; links=[]; failures=[]
    for url in [spec['url']]+spec.get('additional',[]):
        try:
            soup,final=get_page(url,session,robots);status['pages']+=1
            links.extend(notice_links(soup,final))
            results.extend(scan(soup,final,brands,name,brand,day))
        except Exception as e:
            failures.append(str(e)[:180])
    if not status['pages']: raise ValueError('; '.join(failures))
    # Prioritize specific product/brand links before general navigation.
    links.sort(key=lambda x:(not bool(PET.search(x[1]) or brand_matches(x[1],brands)), -len(x[1])))
    al,failed,capped=fetch_details(links,session,robots,status,brands,name,brand,day,5 if brand else 20)
    note=spec.get('note','Openbare pagina’s bekeken; niet alle mogelijke meldingen zijn gegarandeerd zichtbaar.' if brand else 'Alleen de online uitleesbare meldingen; volledig overzicht mogelijk niet beschikbaar.')
    if failures: note+=' Niet uitleesbaar: '+'; '.join(failures)
    if failed: note+=f' {failed} vervolgpagina’s niet uitleesbaar.'
    if capped: note+=' Meer links dan de dagelijkse limiet.'
    # Targeted alternatives are intentionally limited even when they work.
    state='limited' if failures or failed or capped or not brand or spec.get('additional') or spec.get('always_limited') else 'ok'
    return results+al,note,state


def favv_source(spec,session,robots,status,brands,name,day):
    url=spec['url'];seen=set();links=[];failures=[];capped=False
    for _ in range(spec['max_pages']):
        if url in seen: raise ValueError('Herhaalde paginering')
        seen.add(url)
        try:
            soup,final=get_page(url,session,robots)
            cards=[a for a in soup.select('a[href]') if re.search(r'^/nl/producten/(?:terugroeping|waarschuwing|andere)',urlsplit(urljoin(final,a['href'])).path,re.I)]
            if not cards: raise ValueError('Geen herkenbare FAVV-productkaarten')
            status['pages']+=1
        except Exception as e:
            failures.append(str(e)[:180]);break
        for a in cards:
            label=a.get_text(' ',strip=True)
            href=safe_link(a['href'],final)
            if href and (PET.search(label) or brand_matches(label,brands)):
                links.append((href,label))
        next_a=soup.select_one('a[rel="next"], li.pager__item--next a') or next((a for a in soup.select('a[href]') if 'volgende pagina' in a.get_text(' ',strip=True).lower()),None)
        if not next_a: url=None;break
        url=safe_link(next_a['href'],final)
        if not url or urlsplit(url).path!='/nl/producten':
            failures.append('Onverwachte paginering');break
    else: capped=bool(url)
    if not status['pages']: raise ValueError('; '.join(failures))
    # Only relevant detail pages; no cross-card inference.
    al,failed,detail_capped=fetch_details(links,session,robots,status,brands,name,None,day,20)
    note='FAVV-productlijst: maximaal '+str(spec['max_pages'])+' recente overzichtspagina’s; alleen relevante details.'
    if capped or detail_capped: note+=' Limiet bereikt.'
    if failed: note+=f' {failed} details niet uitleesbaar.'
    if failures: note+=' '+ '; '.join(failures)
    return al,note,'limited'


def xml_resource(url,session,robots):
    headers,body,final=get_resource(url,session,robots)
    if 'xml' not in headers.get('Content-Type','').lower() or b'<!DOCTYPE' in body.upper():
        raise ValueError('Geen bruikbare sitemap-XML')
    return ET.fromstring(body),final


def sitemap_source(spec,session,robots,status,brands,name,day):
    root,final=xml_resource(spec['url'],session,robots)
    if root.tag.split('}')[-1]!='sitemapindex': raise ValueError('Onverwachte sitemap-index')
    status['pages']+=1
    sitemap_urls=[]
    for loc in root.findall('./{*}sitemap/{*}loc'):
        if loc.text and safe_link(loc.text,final) and re.search(r'/(?:news/sitemap\.xml|sitemap/\d+\.xml)$',urlsplit(loc.text).path): sitemap_urls.append(loc.text)
    if not sitemap_urls: raise ValueError('Geen herkenbare sitemaps')
    # Index exposes no lastmod for children. Check a bounded sample, not the entire site.
    candidates=[];failed=0;threshold=cutoff(day,spec['lookback_days'])
    for url in sitemap_urls[:spec['max_pages']]:
        try:
            child,child_url=xml_resource(url,session,robots)
            if child.tag.split('}')[-1]!='urlset': raise ValueError('Geen urlset')
            status['pages']+=1
            for loc in child.findall('./{*}url/{*}loc'):
                if not loc.text: continue
                href=safe_link(loc.text,child_url)
                if not href: continue
                path=unquote(urlsplit(href).path).replace('-',' ')
                dt=re.search(r'/nieuws/(\d{4})/(\d{2})/(\d{2})/',path)
                if not dt or iso_day('-'.join(dt.groups()))<threshold: continue
                if NOTICE.search(path) and (PET.search(path) or brand_matches(path,brands)):
                    candidates.append((href,path))
        except Exception: failed+=1
    if status['pages']==1: raise ValueError('Alle deelsitemaps niet uitleesbaar')
    al,details_failed,capped=fetch_details(candidates,session,robots,status,brands,name,None,day,20)
    return al, f'Steekproef van {min(len(sitemap_urls),spec["max_pages"])} van {len(sitemap_urls)} deelsitemaps; laatste {spec["lookback_days"]} dagen; alleen herkenbare URL’s. {failed} deelsitemaps en {details_failed} details mislukt.'+(' Detaillimiet bereikt.' if capped else ''),'limited'


def fsa_source(spec,session,robots,status,brands,name,day):
    threshold=cutoff(day,spec['lookback_days']);results=[];limit=25;failure=None;exhausted=False;seen_pages=set()
    for page in range(spec['max_pages']):
        params={'mineq-created':threshold.isoformat(),'_limit':limit,'_sort':'-created','_offset':page*limit}
        url=spec['url']+'?'+urlencode(params)
        try:
            headers,body,final=get_resource(url,session,robots)
            if 'json' not in headers.get('Content-Type','').lower(): raise ValueError('Geen JSON')
            data=json.loads(body)
            if not isinstance(data,dict) or not isinstance(data.get('items'),list): raise ValueError('Onverwacht FSA-schema')
            signature=json.dumps(data['items'],sort_keys=True,ensure_ascii=False)
            if signature in seen_pages: raise ValueError('FSA herhaalt dezelfde pagina')
            seen_pages.add(signature)
            batch=[]
            for item in data['items']:
                if not isinstance(item,dict) or not isinstance(item.get('title'),str): raise ValueError('Ongeldige FSA-record')
                published=iso_day(item.get('created'))
                if published<threshold or published>iso_day(day): continue
                # One record only, no brand matching across unrelated notices.
                title=item['title']
                products=json.dumps(item.get('productDetails',[]),ensure_ascii=False)
                business=json.dumps(item.get('reportingBusiness',{}),ensure_ascii=False)
                evidence=' '.join([title,products,business,item.get('description') or ''])
                if not PET.search(evidence) or not NOTICE.search(title): continue
                matched=brand_matches(evidence,brands)
                if not matched: continue
                if norm(str(item.get('status',''))).find('withdrawn')>=0: continue
                link=item.get('alertURL')
                if isinstance(link,dict): link=link.get('@id')
                if not isinstance(link,str) or not valid_url(link) or host(link)!='food.gov.uk' or '/news-alerts/alert/' not in urlsplit(link).path: raise ValueError('Onverwachte FSA-meldingslink')
                batch.append(lead(link,matched,name,day,spec['territory'],published.isoformat()))
            status['pages']+=1;results.extend(batch)
            if len(data['items'])<limit: exhausted=True;break
        except Exception as e:
            failure=str(e)[:180];break
    if not status['pages']: raise ValueError(failure)
    note=f'Officiële Britse API; aanmaakdatum laatste {spec["lookback_days"]} dagen; geen bewijs van Nederlandse/Belgische distributie.'
    if not exhausted: note+=' Paginering mogelijk onvolledig.'
    if failure: note+=' '+failure
    return results,note,'limited'


def rappelconso_source(spec,session,robots,status,brands,name,day):
    threshold=cutoff(day,spec['lookback_days'])
    root,final=xml_resource(spec['url'],session,robots)
    channel=root.find('channel')
    if root.tag!='rss' or channel is None or 'aliments pour animaux domestiques' not in norm(channel.findtext('title','')):
        raise ValueError('Onverwachte RappelConso RSS-categorie')
    results=[]
    for item in channel.findall('item'):
        title=item.findtext('title','');desc=item.findtext('description','');link=item.findtext('link','')
        if not title or not desc or not link or not item.findtext('pubDate'):
            raise ValueError('Onvolledig RSS-item')
        published=parsedate_to_datetime(item.findtext('pubDate')).date()
        if published<threshold or published>iso_day(day): continue
        description=BeautifulSoup(desc,'html.parser').get_text(' ',strip=True)
        matched=brand_matches(title+' '+description,brands)
        if not matched: continue
        link=safe_link(link,final)
        if not link or not urlsplit(link).path.startswith('/fiche-rappel/'):
            raise ValueError('Onverwachte RappelConso-meldingslink')
        results.append(lead(link,matched,name,day,spec['territory'],published.isoformat()))
    status['pages']+=1
    return results,f'Officiële Franse RSS voor huisdiervoeding: {len(channel.findall("item"))} feeditems; laatste {spec["lookback_days"]} dagen. Feedvenster beperkt, geen bewijs van Nederlandse/Belgische distributie.','limited'


def check_source(name,spec,brands,day,brand=None):
    if isinstance(spec,str): spec={'url':spec}
    status={'name':name,'url':spec['url'],'brand':brand,'state':'failed','pages':0}
    results=[]
    try:
        with requests.Session() as session:
            session.headers['User-Agent']=AGENT
            robots={};kind=spec.get('kind','html')
            handlers={'favv':favv_source,'sitemap':sitemap_source,'fsa':fsa_source,'rappelconso':rappelconso_source}
            if kind=='html': results,note,state=html_source(spec,session,robots,status,brands,name,brand,day)
            elif kind in handlers: results,note,state=handlers[kind](spec,session,robots,status,brands,name,day)
            else: raise ValueError('Onbekend brontype: '+kind)
            status.update(state=state,note=note)
    except Exception as e:
        status['note']='Bron niet uitleesbaar: '+str(e)[:220]
    return status,results


def merge_alerts(old,new,day):
    previous={a['id']:a for a in old.get('alerts',[])}
    for a in new:
        if a['id'] not in previous: previous[a['id']]=a
        elif not previous[a['id']].get('confirmed'): previous[a['id']]=dict(previous[a['id']],lastSeen=day)
    return sorted(previous.values(),key=lambda a:(a.get('confirmed',False),a.get('firstSeen','')),reverse=True)


def run(cfg,catalog,old,now):
    if old.get('schema')!=1 or not isinstance(old.get('alerts'),list):
        raise ValueError('Bestaande meldingslijst ongeldig; niet overschrijven')
    brands=sorted({p['b'] for p in catalog['products']});day=now[:10]
    jobs=[(name,spec,None) for name,spec in cfg['authorities'].items()]
    jobs.extend((b,cfg['brands'][b],b) for b in brands if b in cfg['brands'])
    statuses=[];new=[]
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures=[pool.submit(check_source,name,spec,brands,day,brand) for name,spec,brand in jobs]
        for future in futures:
            status,alerts=future.result();statuses.append(status);new.extend(alerts)
    for b in brands:
        if b not in cfg['brands']:
            statuses.append(dict(name=b,brand=b,url='',state='failed',pages=0,note='Geen specifieke merkbron ingesteld; algemene waarschuwingen worden wel op deze merknaam gecontroleerd.'))
    return dict(schema=1,checked=now,brands=brands,sources=statuses,alerts=merge_alerts(old,new,day))


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument('--offline',action='store_true',help='Geen netwerk, geen wijzigingen aan recalls.json')
    modes.add_argument('--probe',action='append',metavar='BRON',help='Controleer geselecteerde bron (herhaalbaar), zonder recalls.json te wijzigen')
    parser.add_argument('--config',type=Path,default=CFG)
    parser.add_argument('--catalog',type=Path,default=CAT)
    parser.add_argument('--output',type=Path,default=OUT)
    args=parser.parse_args(argv)
    old=json.loads(args.output.read_text(encoding='utf-8'))
    if args.offline:
        print(f'Offline: {len(old.get("alerts",[]))} bewaarde meldingen; controledatum en bestand ongewijzigd.')
        return
    cfg=json.loads(args.config.read_text(encoding='utf-8'))
    catalog=json.loads(args.catalog.read_text(encoding='utf-8'))
    now=datetime.now(timezone.utc).isoformat()
    if args.probe:
        brands=sorted({p['b'] for p in catalog['products']})
        unknown=[name for name in args.probe if name not in cfg['authorities'] and name not in cfg['brands']]
        if unknown: parser.error('Onbekende bronnen: '+', '.join(unknown))
        for name in dict.fromkeys(args.probe):
            brand=name if name in cfg['brands'] else None
            source=cfg['brands'][name] if brand else cfg['authorities'][name]
            status,alerts=check_source(name,source,brands,now[:10],brand)
            print(json.dumps({'status':status,'mogelijke_meldingen':alerts},ensure_ascii=False))
        return
    data=run(cfg,catalog,old,now)
    tmp=args.output.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');tmp.replace(args.output)
    print(f'{len(data["brands"])} catalogusmerken; {sum(s["state"]!="failed" for s in data["sources"])}/{len(data["sources"])} bronnen bereikbaar; {len(data["alerts"])} bewaarde meldingen.')


if __name__=='__main__': main()

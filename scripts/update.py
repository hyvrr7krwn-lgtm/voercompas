"""Refresh known manufacturer pages; conservative validation, never delete data."""
import json, re, hashlib, unicodedata, time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, urljoin
from urllib.robotparser import RobotFileParser
import requests
from bs4 import BeautifulSoup

PATH=Path(__file__).resolve().parents[1]/'site/catalogus.json'
AGENT='VoerKompasCatalog/1.2'
SESSION=requests.Session(); SESSION.headers['User-Agent']=AGENT
ROBOTS={}

def fetch(url):
    p=urlparse(url); origin=f'{p.scheme}://{p.netloc}'
    if origin not in ROBOTS:
        r=SESSION.get(origin+'/robots.txt',timeout=15)
        if r.status_code==404: ROBOTS[origin]=None
        else:
            r.raise_for_status(); parser=RobotFileParser(); parser.parse(r.text.splitlines()); ROBOTS[origin]=parser
    parser=ROBOTS[origin]
    if parser and not parser.can_fetch(AGENT,url): raise ValueError('robots.txt staat ophalen niet toe')
    time.sleep(1)
    r=SESSION.get(url,timeout=25); r.raise_for_status()
    if urlparse(r.url).hostname!=p.hostname: raise ValueError('Onverwachte domeinverwijzing')
    return BeautifulSoup(r.content,'html.parser')

def norm(s):
    s=unicodedata.normalize('NFKD',s.lower()); s=''.join(c for c in s if not unicodedata.combining(c))
    s=re.sub(r'\basc[- ]','',s); return re.sub(r'[^a-z0-9]+',' ',s).strip()

def ec_rows(soup):
    types={'brokjes':('Brokken',''),'plantaardige brokjes':('Brokken',''),'blik':('Natvoer',' – blik'),'kuipje':('Natvoer',' – kuipje'),'maaltijdzakje':('Natvoer',' – maaltijdzakje')}
    for row in soup.select('tr'):
        cols=[x.get_text(' ',strip=True) for x in row.select('td')]
        if len(cols)!=4: continue
        typ,age,recipe,cal=cols; kind=types.get(norm(typ))
        if not kind or norm(age) not in ('adult','senior'): continue
        m=re.fullmatch(r'(\d{2,3}(?:[.,]\d+)?)\s*kcal\s*/\s*100\s*g',cal,re.I)
        if m:
            k=float(m[1].replace(',','.'))*10
            if 100<=k<=6000: yield kind[0],age.title()+' '+recipe.replace(' (bio)',' bio')+kind[1],k

ME=re.compile(r'(?:metaboli[sz]eerbare energie|metaboli[sz]able energy|metabolische energie)\s*(?:is|value)?\s*[:=–-]?\s*(\d{1,2}(?:[., ]\d{3})|\d{3,4})(?:[,.]\d+)?\s*kcal\s*/\s*kg\b',re.I)
JARCO=re.compile(r'\bEnergiewaarde\s*:?\s*(\d{1,2}(?:[., ]\d{3})|\d{3,4})\s*kcal\s*/\s*kg\b',re.I)
FARM=re.compile(r'\bEnergie\s*:\s*(\d{3,4})\s*kcal\s*/\s*kg\b',re.I)

def read_energy(soup,pattern):
    text=soup.get_text(' ',strip=True); vals={int(re.sub(r'[^0-9]','',m)) for m in pattern.findall(text)}
    return next(iter(vals)) if len(vals)==1 and 100<=next(iter(vals))<=6500 else None

RAW4DOGS_ME = re.compile(r'\b(\d{2,3}(?:[.,]\d+)?)\s*ME\s*\(\s*kcal\s*/\s*100\s*g\s*\)', re.I)
BARFMENU_ENERGY = re.compile(r'\bEnergie\s*:\s*(\d{2,3}(?:[.,]\d+)?)\s*\(\s*kcal\s*/\s*100\s*g\s*\)', re.I)
DARF_ENERGY = re.compile(r'\bEnergie\s*kcal\s*/\s*100\s*g\s*:?\s*(\d{2,3}(?:[.,]\d+)?)\b', re.I)

def read_raw_energy(soup, brand):
    pattern = {'Raw4Dogs': RAW4DOGS_ME, 'BARFmenu': BARFMENU_ENERGY, 'DARF': DARF_ENERGY}[brand]
    raw = soup.get_text(' ', strip=True)
    vals = {round(float(m.replace(',', '.')) * 10, 2) for m in pattern.findall(raw)}
    if len(vals) != 1:
        return None
    k = next(iter(vals))
    return k if 100 <= k <= 6500 else None

# FEDIAF (NRC 2006) predictive energy equation for prepared dog foods.
# The result is a calculation from the declared proximate analysis, not a measured ME.
def estimate_dog_me(analysis):
    p, f, fibre, ash, moisture = (analysis[key] for key in ('protein','fat','fibre','ash','moisture'))
    if not all(0 <= v <= 100 for v in (p, f, fibre, ash, moisture)) or moisture >= 100:
        return None
    nfe = 100 - p - f - fibre - ash - moisture
    if nfe < 0:
        return None
    ge = 5.7*p + 9.4*f + 4.1*(nfe + fibre)
    digestibility = 91.2 - 1.43 * fibre * 100 / (100 - moisture)
    me = int((ge*digestibility/100 - 1.04*p) + 0.5) * 10
    return me if 100 <= me <= 6500 else None

def read_barf_kibble_analysis(soup):
    raw = soup.get_text(' ', strip=True)
    pattern = r'analytische\s+bestanddelen\s*:?\s*(.{0,400})'
    blocks = re.findall(pattern, raw, flags=re.I|re.S)
    values = {}
    for key, name in (('protein','ruw eiwit'),('fat','ruw vet'),('fibre','ruwe celstof'),('ash','ruwe as'),('moisture','vocht')):
        vals = {float(m.replace(',', '.')) for block in blocks for m in re.findall(r'\b'+name+r'\s*:?\s*(\d{1,2}(?:[.,]\d+)?)\s*%', block, flags=re.I)}
        if len(vals) != 1:
            return None
        values[key] = next(iter(vals))
    return values

def main():
    data=json.loads(PATH.read_text()); products=data['products']; report=[]; now=datetime.now(timezone.utc).isoformat(); success=0
    def apply(p,k,allow=True):
        if not allow and p['k']!=k:
            report.append(f"{p['b']} – {p['n']}: gemelde energie {k} kcal/kg; ME niet bevestigd, oude waarde behouden."); return
        if abs(k-p['k'])/p['k']>0.20:
            report.append(f"{p['b']} – {p['n']}: verschil >20% ({p['k']} → {k}); etiketcontrole nodig."); return
        if p['k']!=k:
            report.append(f"{p['b']} – {p['n']}: {p['k']} → {k} kcal/kg."); p['k']=k
        p['checked']=now
        return True
    ec=[p for p in products if p['b']=='Edgard & Cooper']
    try:
        rows=list(ec_rows(fetch(ec[0]['u']))); keys=[(t,norm(n)) for t,n,k in rows]
        if len(rows)<10 or len(keys)!=len(set(keys)): raise ValueError('Calorietabel onvolledig of dubbelzinnig')
        existing={(p['t'],norm(p['n'])):p for p in ec}
        for typ,name,k in rows:
            p=existing.get((typ,norm(name)))
            if p: apply(p,k)
            else:
                pid='ec-'+hashlib.sha256((typ+'|'+norm(name)).encode()).hexdigest()[:16]
                products.append(dict(id=pid,b='Edgard & Cooper',t=typ,n=name,k=k,u=ec[0]['u'],v=False,checked=now))
                report.append('Nieuw Edgard & Cooper – '+name+'; controleer op het etiket of dit volledig diervoeder is.')
        missing=set(existing)-set(keys)
        for key in sorted(missing): report.append('Niet meer eenduidig in tabel: Edgard & Cooper – '+existing[key]['n']+'; oude vermelding behouden.')
        success+=1
    except Exception as e: report.append('Edgard & Cooper: controle mislukt: '+str(e)[:160])
    ydolo=[p for p in products if p['b']=='YDOLO']
    if ydolo:
        try:
            soup=fetch(ydolo[0]['u']); found={}; mode=None
            for heading in soup.find_all(['h2','h3']):
                label=norm(heading.get_text(' ',strip=True))
                if heading.name=='h2':
                    if 'ontdek onze recepten' in label: mode='semi'
                    elif 'ontdek ons natvoer' in label: mode='wet'
                    else: mode=None
                    continue
                if not mode or not label.startswith('ydolo healthy pure '): continue
                recipe=label.removeprefix('ydolo healthy pure ')
                slug={'wild fish':'fish','duck':'duck','iberico':'iberico','chicken':'chicken'}.get(recipe)
                if not slug: continue
                parts=[]
                for el in heading.next_elements:
                    if getattr(el,'name',None) in ('h2','h3'): break
                    if isinstance(el,str): parts.append(str(el))
                vals={int(v) for v in re.findall(r'metaboliseerbare energie\s*[:=]?\s*(\d{3,4})\s*kcal\s*/\s*kg',' '.join(parts),re.I)}
                if len(vals)==1: found.setdefault('ydolo-'+mode+'-'+slug,set()).update(vals)
            for p in ydolo:
                vals=found.get(p['id'],set())
                if len(vals)==1:
                    k=next(iter(vals))
                    if 100<=k<=6500: apply(p,k); success+=1; continue
                report.append('YDOLO – '+p['n']+' ('+p['t']+'): geen eenduidige receptwaarde; oude waarde behouden.')
        except Exception as e: report.append('YDOLO: controle mislukt: '+str(e)[:160])
    for p in products:
        if p['b'] in ('Edgard & Cooper','YDOLO'): continue
        if p.get('source') and not p['source'].startswith('Fabrikant'):
            report.append(p['b']+' – '+p['n']+': externe bron; etiketcontrole nodig, oude waarde behouden.')
            continue
        try:
            soup=fetch(p['u']); k=read_energy(soup,ME); explicit=k is not None
            if p['id'] in ('barfmenu-brok-natuurlijk','barfmenu-brok-deluxe'):
                if explicit:
                    if apply(p,k):
                        p['estimated']=False
                        p['source']='Fabrikant (metaboliseerbare energie)'
                        success+=1
                elif p.get('estimated'):
                    analysis=read_barf_kibble_analysis(soup)
                    if analysis is None: raise ValueError('Geen eenduidige volledige analytische samenstelling')
                    k=estimate_dog_me(analysis)
                    if k is None: raise ValueError('Ongeldige analytische samenstelling voor ME-schatting')
                    if apply(p,k):
                        p['analysis']=analysis
                        report.append(p['b']+' – '+p['n']+': ME geschat volgens FEDIAF uit fabrikantgegevens.')
                        success+=1
                else:
                    report.append(p['b']+' – '+p['n']+': bevestigde ME niet teruggevonden; oude waarde behouden.')
                continue
            if k is None and p['b'] in ('Raw4Dogs','BARFmenu','DARF'):
                k=read_raw_energy(soup,p['b']); explicit=p['b']=='Raw4Dogs' and k is not None
            if k is None and p['b']=='Farm Food': k=read_energy(soup,FARM)
            if k is None and p['b']=='Jarco': k=read_energy(soup,JARCO)
            if p['b']=='Calibra' and p.get('source','').startswith('Fabrikant (Britse'):
                if k is not None and k!=p['k']:
                    report.append(p['b']+' – '+p['n']+': Britse bron meldt '+str(k)+' kcal/kg; NL-etiketcontrole nodig, oude waarde behouden.')
                    continue
            if k is None and p['b'] in ('Purina Pro Plan','Eukanuba','VITALstyle','Wellness CORE','Pedigree'):
                raw=soup.get_text(' ',strip=True)
                patterns={
                    'Purina Pro Plan':r'metaboliseerbare energie\s*(?:\([^)]{0,100}\))?\s*:\s*(\d{3,4})\s*kcal\s*/\s*kg',
                    'Eukanuba':r'metaboliseerbare energie\s*(?:\([^)]{0,100}\))?\s*:\s*(\d{3,4})\s*kcal\s*/\s*kg',
                    'VITALstyle':r'energiegehalte\s*\(metaboliseerbare energie\)\s*:?\s*(\d{1,2}(?:[. ]\d{3})|\d{2,4})\s*kcal\s*/\s*(kg|100\s*(?:gram|g))\b',
                    'Wellness CORE':r'caloriegehalte\s*(?:\(berekend\))?\s*:\s*(\d{3,4})\s*kcal\s*/\s*kg',
                    'Pedigree':r'100\s*g\s*zakje\s*=\s*(\d{2,3})\s*kcal'
                }
                vals=set()
                for m in re.finditer(patterns[p['b']],raw,re.I):
                    value=int(re.sub(r'\D','',m[1]))
                    if p['b']=='Pedigree' or (p['b']=='VITALstyle' and m[2].startswith('100')): value*=10
                    vals.add(value)
                if len(vals)==1 and 100<=next(iter(vals))<=6500: k=next(iter(vals)); explicit=p['b']!='Pedigree'
            if k is None: raise ValueError('Geen eenduidige energie in kcal/kg gevonden')
            apply(p,k,explicit); success+=1
        except Exception as e: report.append(f"{p['b']} – {p['n']}: oude waarde behouden ({str(e)[:120]}).")
    try:
        url='https://www.farmfood.nl/producten/'; soup=fetch(url)
        known={p['u'].rstrip('/') for p in products if p['b']=='Farm Food'}
        links={urljoin(url,a['href']).rstrip('/') for a in soup.select('a[href]')}
        unknown=sorted(x for x in links if x.startswith('https://www.farmfood.nl/product/') and x not in known)
        if unknown: report.append('Andere Farm Food productlinks gevonden (mogelijk snacks/aanvullend voer; handmatige controle): '+', '.join(unknown)[:3000])
    except Exception as e: report.append('Farm Food assortiment: controle mislukt: '+str(e)[:120])
    report.insert(0,f'{success} broncontroles met herkenbare energiedata; overige waarden behouden. Nieuwe producten buiten de Edgard & Cooper tabel vereisen beoordeling.')
    data.update(checked=now,report=report,successful_checks=success); tmp=PATH.with_suffix('.tmp'); tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n'); tmp.replace(PATH)
    print(report[0])

if __name__=='__main__': main()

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

ME=re.compile(r'(?:metaboli[sz]eerbare energie|metaboli[sz]able energy|metabolizable energy|metabolische energie)\s*[:=–-]?\s*(\d{1,2}(?:[., ]\d{3})|\d{3,4})(?:[,.]\d+)?\s*kcal\s*/\s*kg\b',re.I)
FARM=re.compile(r'\bEnergie\s*:\s*(\d{3,4})\s*kcal\s*/\s*kg\b',re.I)

def read_energy(soup,pattern):
    text=soup.get_text(' ',strip=True); vals={int(re.sub(r'[^0-9]','',m)) for m in pattern.findall(text)}
    return next(iter(vals)) if len(vals)==1 and 100<=next(iter(vals))<=6500 else None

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
    for p in products:
        if p['b']=='Edgard & Cooper': continue
        try:
            soup=fetch(p['u']); k=read_energy(soup,ME); explicit=k is not None
            if k is None and p['b']=='Farm Food': k=read_energy(soup,FARM)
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
    data.update(checked=now,report=report); tmp=PATH.with_suffix('.tmp'); tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n'); tmp.replace(PATH)
    print(report[0])

if __name__=='__main__': main()

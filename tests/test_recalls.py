"""Offline regression tests: no network requests; synthetic notices are NOT real warnings."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from bs4 import BeautifulSoup
import requests

MODULE=Path(__file__).resolve().parents[1]/'scripts/recalls.py'
spec=importlib.util.spec_from_file_location('recalls',MODULE)
r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
SNAPSHOT=Path(__file__).with_name('recalls_snapshot.json')
DAY='2026-12-26'
BRANDS=['Hill’s','Prins','Renske','KIVO']
HTML={'Content-Type':'text/html'}
XML={'Content-Type':'application/xml'}
JSON={'Content-Type':'application/json'}
ROB={'Content-Type':'text/plain'}
BASE='https://example.test'
GOOD='<html><main><h1>Actueel</h1><p>'+('Informatie over dierenvoeding. '*10)+'</p></main></html>'
HILL='<html><main><h1>Veiligheidswaarschuwing Hill’s hondenvoer</h1><p>Batch TEST1234. Mogelijke salmonella. Niet voeren. Breng het product terug naar het verkooppunt.</p></main></html>'

def response(body,headers=HTML,status=200):
    return status,headers,body.encode() if isinstance(body,str) else body

def route(mapping,calls):
    def get(session,url,delay=1):
        calls.append((url,delay))
        result=mapping[url]
        if isinstance(result,Exception): raise result
        return result
    return get

class RobotsTests(unittest.TestCase):
    def test_wildcards_anchors_allow_specificity_delay(self):
        p=r.Robots('User-agent: *\nDisallow: /api/\nDisallow: /*?secret=*\nAllow: /api/public$\nCrawl-delay: 3')
        self.assertFalse(p.can_fetch(BASE+'/api/x'))
        self.assertTrue(p.can_fetch(BASE+'/api/public'))
        self.assertFalse(p.can_fetch(BASE+'/api/public?a=x'))
        self.assertFalse(p.can_fetch(BASE+'/x?secret=1'))
        self.assertEqual(p.delay,3)
    def test_agent_specific_group(self):
        p=r.Robots('User-agent: *\nDisallow: /\nUser-agent: VoerKompasRecallMonitor\nAllow: /public')
        self.assertTrue(p.can_fetch(BASE+'/public'))
    def test_robot_403_never_requests_page(self):
        calls=[]
        with patch.object(r,'request_once',side_effect=route({BASE+'/robots.txt':requests.HTTPError('403 Forbidden robots.txt')},calls)):
            status,alerts=r.check_source('Test',BASE+'/',BRANDS,DAY,'Prins')
        self.assertEqual(status['state'],'failed')
        self.assertFalse(alerts);self.assertEqual([x[0] for x in calls],[BASE+'/robots.txt'])
    def test_robot_denied_never_requests_page(self):
        calls=[]
        with patch.object(r,'request_once',side_effect=route({BASE+'/robots.txt':response('User-agent: *\nDisallow: /',ROB)},calls)):
            status,alerts=r.check_source('Test',BASE+'/',BRANDS,DAY,'Prins')
        self.assertEqual(status['state'],'failed');self.assertFalse(alerts);self.assertEqual(len(calls),1)
    def test_robot_html_or_plain_block_fails(self):
        for body,headers in [('<html>Forbidden</html>',HTML),('Access denied',ROB)]:
            with self.subTest(body=body):
                with patch.object(r,'request_once',return_value=response(body,headers)) as mock:
                    self.assertRaises(ValueError,r.get_page,BASE+'/',None,{})
                    self.assertEqual(mock.call_count,1)
    def test_redirect_rechecks_new_host(self):
        calls=[];dest='https://www.example.test/news'
        with patch.object(r,'request_once',side_effect=route({BASE+'/robots.txt':response('User-agent: *\nAllow: /',ROB), BASE+'/':response('',{'Location':dest},302), 'https://www.example.test/robots.txt':response('User-agent: *\nDisallow: /news',ROB)},calls)):
            self.assertRaisesRegex(ValueError,'robots.txt',r.get_page,BASE+'/',None,{})
        self.assertEqual([x[0] for x in calls],[BASE+'/robots.txt',BASE+'/','https://www.example.test/robots.txt'])
    def test_external_redirect_not_followed(self):
        calls=[]
        with patch.object(r,'request_once',side_effect=route({BASE+'/robots.txt':response('',ROB,404),BASE+'/':response('',{'Location':'https://external.test/'},302)},calls)):
            self.assertRaises(ValueError,r.get_page,BASE+'/',None,{})
        self.assertEqual(len(calls),2)
    def test_crawl_delay_passed(self):
        calls=[]
        with patch.object(r,'request_once',side_effect=route({BASE+'/robots.txt':response('User-agent: *\nCrawl-delay: 4',ROB),BASE+'/':response(GOOD)},calls)):
            r.get_page(BASE+'/',None,{})
        self.assertEqual(calls[-1][1],4)
    def test_robot_404_allows_and_captcha_rejected(self):
        calls=[]
        for content in ['<html><main>Please enable JavaScript to view the page content. Your support ID is: 123</main></html>','<html><main></main><script>'+('a'*500)+'</script></html>']:
            with patch.object(r,'request_once',side_effect=route({BASE+'/robots.txt':response('',ROB,404),BASE+'/':response(content)},calls)):
                self.assertRaises(ValueError,r.get_page,BASE+'/',None,{})

class SourceTests(unittest.TestCase):
    def test_original_alert_schema_and_aliases(self):
        soup=BeautifulSoup(HILL,'html.parser')
        [notice]=r.scan(soup,BASE+'/notice',BRANDS,'Test',None,DAY)
        self.assertEqual(notice['brands'],['Hill’s']);self.assertFalse(notice['confirmed']);self.assertTrue(notice['id'].startswith('scan-'))
    def test_known_kivo_not_duplicated(self):
        soup=BeautifulSoup('<main>Veiligheidswaarschuwing KIVO hondenvoer batch 260921 salmonella</main>','html.parser')
        self.assertEqual(r.scan(soup,BASE,BRANDS,'KIVO','KIVO',DAY),[])
    def test_alternative_group_one_status_and_partial(self):
        spec={'url':BASE+'/news','additional':[BASE+'/home']}
        with patch.object(r,'get_page',side_effect=[ValueError('403'),(BeautifulSoup(GOOD,'html.parser'),BASE+'/home')]):
            status,alerts=r.check_source('Prins',spec,BRANDS,DAY,'Prins')
        self.assertEqual(status['brand'],'Prins');self.assertEqual(status['state'],'limited');self.assertEqual(status['pages'],1);self.assertIn('403',status['note']);self.assertEqual(alerts,[])
    def test_favv_pagination_and_detail_local(self):
        url=BASE+'/nl/producten'; detail=BASE+'/nl/producten/terugroeping-test'
        first='<main><a href="/nl/producten/terugroeping-koek">Terugroeping koekjes</a><a href="?page=1" rel="next">Volgende</a></main>'
        second='<main><a href="/nl/producten/terugroeping-test">Terugroeping Hill’s hondenvoer</a></main>'
        def f(u,*args):
            return BeautifulSoup({url:first,url+'?page=1':second,detail:HILL}[u],'html.parser'),u
        with patch.object(r,'get_page',side_effect=f):
            status,alerts=r.check_source('FAVV',{'url':url,'kind':'favv','max_pages':3},BRANDS,DAY)
        self.assertEqual(status['pages'],3);self.assertEqual(status['state'],'limited')
        self.assertEqual(len(alerts),1);self.assertEqual(alerts[0]['url'],detail)
    def test_favv_partial_after_first_page(self):
        url=BASE+'/nl/producten'
        soup=BeautifulSoup('<main><a href="/nl/producten/terugroeping-koek">Terugroeping koekjes</a><a href="?page=1" rel="next">Volgende</a></main>','html.parser')
        with patch.object(r,'get_page',side_effect=[(soup,url),ValueError('CAPTCHA')]):
            status,alerts=r.check_source('FAVV',{'url':url,'kind':'favv','max_pages':3},BRANDS,DAY)
        self.assertEqual(status['state'],'limited');self.assertIn('CAPTCHA',status['note']);self.assertEqual(alerts,[])
    def test_sitemap_recent_relevant_only(self):
        index=BASE+'/sitemap.xml';child=BASE+'/sitemap/1.xml';notice=BASE+'/actueel/nieuws/2026/12/20/veiligheidswaarschuwing-hills-hondenvoer'
        idx=f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>{child}</loc></sitemap></sitemapindex>'
        page=f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>{notice}</loc></url><url><loc>{BASE}/actueel/nieuws/2021/01/01/veiligheidswaarschuwing-hondenvoer</loc></url><url><loc>{BASE}/niet-een-melding</loc></url></urlset>'
        calls=[]
        with patch.object(r,'get_resource',side_effect=lambda u,*a:(XML,{index:idx,child:page}[u].encode(),u)),patch.object(r,'get_page',side_effect=lambda u,*a:(calls.append(u) or BeautifulSoup(HILL,'html.parser'),u)):
            status,alerts=r.check_source('NVWA',{'url':index,'kind':'sitemap','max_pages':2,'lookback_days':90},BRANDS,DAY)
        self.assertEqual(calls,[notice]);self.assertEqual(status['pages'],3);self.assertEqual(len(alerts),1)
    def test_fsa_country_date_and_no_cross_record(self):
        spec={'url':'https://data.food.gov.uk/food-alerts/id.json','kind':'fsa','max_pages':2,'lookback_days':90,'territory':'Verenigd Koninkrijk'}
        def item(title,created,ident):
            return {'title':title,'created':created,'alertURL':'https://www.food.gov.uk/news-alerts/alert/'+ident,'description':'Batch TEST123'}
        data={'items':[item('Hill’s recalls dog food',DAY,'test1'),item('Renske recalls dog food','2019-01-01','old'),item('Prins recalls biscuits',DAY,'human'),item('Dog food recalls',DAY,'unknown')]}
        with patch.object(r,'get_resource',return_value=(JSON,json.dumps(data).encode(),spec['url'])):
            status,alerts=r.check_source('FSA',spec,BRANDS,DAY)
        self.assertEqual(status['state'],'limited');self.assertEqual(len(alerts),1)
        self.assertEqual(alerts[0]['brands'],['Hill’s']);self.assertIn('Verenigd Koninkrijk',alerts[0]['details']);self.assertFalse(alerts[0]['confirmed'])
    def test_fsa_html_or_unknown_schema_is_failed(self):
        spec={'url':'https://data.food.gov.uk/food-alerts/id.json','kind':'fsa','max_pages':1,'lookback_days':90,'territory':'Verenigd Koninkrijk'}
        for headers,body in [(HTML,b'<html>challenge</html>'),(JSON,b'{}')]:
            with patch.object(r,'get_resource',return_value=(headers,body,spec['url'])):
                status,alerts=r.check_source('FSA',spec,BRANDS,DAY)
            self.assertEqual(status['state'],'failed');self.assertEqual(alerts,[])
    def test_rappelconso_rss_country_and_age(self):
        def item(b,d,i):
            return f'<item><title>{b} TEST</title><description>&lt;p&gt;{b} TEST&lt;/p&gt;</description><pubDate>{d}</pubDate><link>{BASE}/fiche-rappel/{i}/Interne</link></item>'
        url=BASE+'/rss?categorie=0104'
        spec={'url':url,'kind':'rappelconso','lookback_days':90,'territory':'Frankrijk'}
        feed='<rss><channel><title>Derniers rappels consommateurs - catégorie : Aliments pour animaux domestiques</title>'+item('Renske','Sat, 26 Dec 2026 10:00:00 GMT',1)+item('Hill’s','Sun, 01 Jan 2023 11:00:00 GMT',2)+'</channel></rss>'
        with patch.object(r,'get_resource',return_value=(XML,feed.encode(),url)):
            status,alerts=r.check_source('RappelConso',spec,BRANDS,DAY)
        self.assertEqual(status['state'],'limited');self.assertEqual(len(alerts),1);self.assertIn('Frankrijk',alerts[0]['details'])
    def test_rappelconso_wrong_category_fails(self):
        url=BASE+'/rss?categorie=0104'
        spec={'url':url,'kind':'rappelconso','lookback_days':90,'territory':'Frankrijk'}
        with patch.object(r,'get_resource',return_value=(XML,b'<rss><channel><title>Another category</title></channel></rss>',url)):
            status,alerts=r.check_source('RappelConso',spec,BRANDS,DAY)
        self.assertEqual(status['state'],'failed');self.assertEqual(alerts,[])
    def test_still_one_status_per_catalog_brand(self):
        cfg=json.loads((MODULE.parent/'recall_sources.json').read_text())
        old=json.loads(SNAPSHOT.read_text())
        cat={'products':[{'b':b} for b in old['brands']]}
        def failed(name,spec,brands,day,brand):
            return {'name':name,'url':spec if isinstance(spec,str) else spec['url'],'brand':brand,'state':'failed','pages':0},[]
        with patch.object(r,'check_source',side_effect=failed):
            data=r.run(cfg,cat,old,DAY+'T12:00:00+00:00')
        self.assertEqual(data['schema'],1)
        self.assertEqual(len([s for s in data['sources'] if s['brand']]),len(old['brands']))
        self.assertEqual(data['alerts'],old['alerts'])
    def test_merge_retains_confirmed_and_old_unseen(self):
        old=json.loads(SNAPSHOT.read_text())
        confirmed=old['alerts'][0];unseen=r.lead(BASE+'/old',['Renske'],'Test','2026-12-20');old['alerts'].append(unseen)
        new=r.lead(BASE+'/new',['Hill’s'],'Test',DAY)
        out=r.merge_alerts(old,[dict(confirmed,confirmed=False,details='wrong'),new],DAY)
        self.assertIn(confirmed,out);self.assertIn(unseen,out);self.assertIn(new,out)
        updated=r.merge_alerts({'alerts':[new]},[new],DAY)
        self.assertEqual(updated[0]['lastSeen'],DAY)
    def test_offline_exact_bytes_and_no_network(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'recalls.json';p.write_bytes(SNAPSHOT.read_bytes())
            with patch.object(r,'check_source',side_effect=AssertionError('network')) as mocked:
                r.main(['--offline','--output',str(p)])
                mocked.assert_not_called()
            self.assertEqual(p.read_bytes(),SNAPSHOT.read_bytes())
    def test_probe_does_not_replace_json(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);p=root/'recalls.json';p.write_bytes(SNAPSHOT.read_bytes())
            cfg=root/'cfg.json';cfg.write_text(json.dumps({'brands':{'Prins':BASE},'authorities':{}}))
            cat=root/'cat.json';cat.write_text(json.dumps({'products':[{'b':'Prins'}]}))
            with patch.object(r,'check_source',return_value=({'state':'limited'},[])) as mocked:
                r.main(['--probe','Prins','--output',str(p),'--config',str(cfg),'--catalog',str(cat)])
                mocked.assert_called_once()
            self.assertEqual(p.read_bytes(),SNAPSHOT.read_bytes())
    def test_failed_write_does_not_replace_old_json(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'recalls.json';p.write_bytes(SNAPSHOT.read_bytes())
            cfg=Path(d)/'cfg.json';cfg.write_text('{}')
            cat=Path(d)/'cat.json';cat.write_text('{}')
            with patch.object(r,'run',side_effect=ValueError('failure')):
                self.assertRaises(ValueError,r.main,['--output',str(p),'--config',str(cfg),'--catalog',str(cat)])
            self.assertEqual(p.read_bytes(),SNAPSHOT.read_bytes())

if __name__=='__main__': unittest.main()

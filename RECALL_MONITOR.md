# VoerKompas – terugroepmonitor en gelezen meldingen

Onderzoek en proefrun: **26 december 2026** (Nederlandse datum).

## Wat is gewijzigd?

- `scripts/recalls.py`: voorzichtige broncontrole, redirects per bestemming opnieuw aan robots.txt toetsen, 403/429/andere fout niet omzeilen, herkenbare user-agent, crawl-delay, begrensde requests en responsgrootte. Geen schijnsucces bij HTML-challenges of JavaScript-shells. Bewaart schema 1 en bestaande meldingen; automatisch gedetecteerde waarschuwingen worden niet bevestigd.
- `scripts/recall_sources.json`: alle bestaande bronnen behouden, Prins/Renske naar beter uitleesbare Nederlandstalige pagina's; FAVV-paginering; drie aanvullende autoriteitsbronnen. Hill's blijft als Nederlandse fabrikantbron geregistreerd, bij succes bewust beperkt.
- `site/index.html`: versie 2.5. Leesstatus per melding en inhoudsversie in lokale opslag. Individueel of alles markeren; gelezen meldingen staan in een uitklapbare geschiedenis, waar ze opnieuw zichtbaar gemaakt kunnen worden. Nieuw ID of inhoudelijk gewijzigde melding wordt weer ongelezen; een dagelijkse controledatum of lastSeen verandert niets. Veiligheidswaarschuwingen bij geselecteerd voer en de ingebouwde KIVO-melding blijven behouden.
- `site/sw.js`: cacheversie v16; dezelfde network-first strategie en offline fallback. De bestaande `site/recalls.json` wordt niet meegeleverd als vervangingsbestand en mag niet worden overschreven met een testfixture.
- `tests/`: offline Python-regressies, offline Node-tests voor de echte inline leeslogica/serviceworker met DOM- en cache-doubles, en oorspronkelijke JSON als testfixture. Geen externe verbindingen in de regressietests.

## Bronnen en toegangscontrole

Proeven met de herkenbare user-agent `VoerKompasRecallMonitor/1.0`, geen browserimitatie, geen CAPTCHA-oplossing of proxy-omzeiling. Eerst robots.txt, dan alleen een toegestane URL. Een 404 op robots.txt betekent dat er op dat moment geen gepubliceerde robotsregels zijn; het is geen algemene toestemming of garantie. Het gedrag op de GitHub Actions-runner kan afwijken.

| Bron | Resultaat op 26 december | Gebruik |
|---|---|---|
| [Hill's NL](https://www.hillspet.nl/) | Eerste directe robots-proef HTTP 403. Latere normale proefrun met dezelfde user-agent werkte: 1 HTML-pagina, geen automatische lead. Toegang wisselt. | Behouden; bij succesvolle scan limited, anders failed. Geen bypass. |
| [Prins Actueel](https://www.prinspetfoods.nl/nl_NL/actueel) en [home](https://www.prinspetfoods.nl/nl_NL/) | Robots 200 (crawl-delay 1 sec, bepaalde routes uitgesloten); actueel HTTP 200, 12.024 tekens hoofdinhoud; beide pagina's gescand. | Beperkt merkonderzoek; geen volledige terugroeplijst. |
| [Renske NL](https://www.renske.com/nl/) en [kennisbank](https://www.renske.com/nl/kennisbank) | Robots 200; oude root 200 met maar 64 tekens, NL-route 200/4.953 tekens en kennisbank 200/2.330 tekens; beide gescand. | Beperkt merkonderzoek. |
| [NVWA recent](https://www.nvwa.nl/actueel/veiligheidswaarschuwingen) / [overzicht](https://www.nvwa.nl/actueel/veiligheidswaarschuwingen/overzicht) | Robots 200, geen Disallow; recente pagina 200 met laatste drie berichten. Overzicht 200, maar de volledige waarschuwingenlijst staat niet in statische HTML. Zoekpagina eveneens afhankelijk van JS. | Bestaande bron behouden, beperkt. |
| [NVWA sitemap](https://www.nvwa.nl/sitemap.xml) | Robots noemt deze sitemap. XML 200, index met 77 deelsitemaps; probe las 8 ervan plus index. News-sitemap leeg. Geen cataloguslead gevonden in gekozen URL-steekproef. | Maximaal 8 deelsitemaps, 90 dagen en 20 relevante details. Geen compleet archief. |
| [FAVV](https://favv-afsca.be/nl/producten) | Robots 200; HTML-productlijst 200 en volgende-paginalink aanwezig; 3 overzichtspagina's gelezen. Afzonderlijke webweergave toonde CAPTCHA. | Maximaal 3 overzichtspagina's en 20 relevante details; CAPTCHA = geen automatische toegang. |
| [FSA API](https://data.food.gov.uk/food-alerts/ui/reference) | Robots 404; gedocumenteerde API JSON HTTP 200; 2 resultaatpagina's met huidige datumfilter, geen cataloguslead. De in documentatie genoemde `since` parameter gaf 400; live-werkende `mineq-created` gebruikt. | VK-only, 90 dagen, maximaal 4 × 25 records. [Historisch Hill’s-voorbeeld](https://data.food.gov.uk/food-alerts/id/FSA-PRIN-03-2019.html) bewijst dat huisdiervoeding in de API voorkomt, niet dat die oude actie nu geldt. |
| [RappelConso RSS huisdiervoeding](https://rappel.conso.gouv.fr/rss?categorie=0104) | Robots 404 op de publieke consumentenwebsite. Categoriepagina 200; officiële RSS-keuzemenu verwijst naar categoriecode 0104. RSS 200 text/xml, 20 feeditems; dezelfde feedinhoud met nieuwe RSS-parser getest. | Franse huisdiervoedingscategorie, maximaal de beschikbare RSS-items en 90 dagen. |

De aanvullende FSA- en Franse meldingen zijn *mogelijke* leads met expliciete territoriale waarschuwing; zij tonen niet aan dat een product in Nederland of België gedistribueerd is. Zij tellen als algemene bronnen, niet als afzonderlijke merkbronnen. In de geselecteerde live proefrun zijn geen nieuwe catalogusleads gevonden; dat is geen veiligheidsverklaring.

### Niet geautomatiseerd

- [NVWA-inschrijving](https://www.nvwa.nl/abonneren) biedt een nieuwsbrief voor voedsel en diervoeders en RSS-abonnementen. Het oude gekoppelde [mailarchief](https://e-mailabonnementen.rijksoverheid.nl/x/plugin/?MIDRID=S7Y1szQGAAA25&Z=1288012488&pLang=nl&pName=mailing_archive) was via webweergave leesbaar maar robots.txt verbiedt alle paden. Niet geautomatiseerd; de officiële nieuwsbrief is een zinvolle handmatige aanvulling. Geen inschrijving gedaan.
- [RASFF](https://food.ec.europa.eu/food-safety/rasff_en): officiële Europese uitwisseling. Openbaar venster heeft geen bedrijfs- of merknamen; een melding kan daarom niet betrouwbaar automatisch aan een catalogusmerk worden gekoppeld. Handmatige controle aanbevolen.
- [RappelConso open data](https://rappel.conso.gouv.fr/support/open-data) is voor hergebruik gepubliceerd, maar op het ministerieportaal `data.economie.gouv.fr` zegt robots.txt voor algemene crawlers `Disallow: /api/`. Geen directe API-scrape; in plaats daarvan de expliciet aangeboden RSS van de consumentenwebsite. [CGU](https://rappel.conso.gouv.fr/support/cgu-consommateurs). 
- [FDA Recalls & Withdrawals](https://www.fda.gov/animal-veterinary/safety-health/recalls-withdrawals) en het [historische Hill's-bericht](https://www.fda.gov/animal-veterinary/outbreaks-and-advisories/fda-alerts-pet-owners-and-veterinarians-about-potentially-toxic-levels-vitamin-d-33-varieties-hills) (in 2021 afgesloten) zijn VS-specifiek. FDA robots vraagt 30 seconden crawl-delay. Niet opgenomen in dagelijkse NL/BE-monitor.
- Contactkanalen: [Prins](https://www.prinspetfoods.nl/contact?language=en), [Renske](https://www.renske.com/nl/contact) en [Hill’s België](https://www.hillspet.be/nl-be/contact-us). Zo nodig vragen om een openbare, stabiele terugroepfeed; geen berichten verstuurd.

NVWA beschrijft [hergebruik](https://www.nvwa.nl/service/copyright) (CC0 met uitzonderingen), FSA API vermeldt Open Government Licence 3 en Franse openbare data Licence Ouverte. De monitor bewaart slechts eigen waarschuwingstekst, merk, bron-URL en datum. Dit is geen juridische audit van alle gebruiksvoorwaarden. Bij een blokkade wordt gestopt.

## Gebruik en regressietests

Uit projectroot, Python 3.12 en Node 18 of nieuwer:

```bash
python -m pip install 'requests>=2.32,<3' 'beautifulsoup4>=4.12,<5'
python -m unittest discover -s tests -v
node --test tests/test_recall_ui.cjs
python scripts/recalls.py --offline
python scripts/recalls.py --probe 'Hill’s' --probe Prins --probe Renske
python scripts/recalls.py --probe 'NVWA – sitemap (steekproef)' --probe 'FAVV België'
python scripts/recalls.py --probe 'FSA Verenigd Koninkrijk' --probe 'RappelConso Frankrijk'
```

`--probe` is read-only en toont de status en mogelijke meldingen in de console; `--offline` laat het JSON-bestand en de datum exact ongemoeid. Zonder argumenten blijft de dagelijkse bestaande workflow werken: output atomair schrijven, bestaande meldingen behouden, ook wanneer bronnen mislukken. Voor gewone uitvoering zijn de echte `site/catalogus.json` en bestaande `site/recalls.json` nodig. Bij een los uitgepakt downloadpakket: kopieer alleen de aangepaste bestanden in het project, **niet** de testfixture naar site/.

Tests op 26 december: 24 Python-regressies en 7 Node-regressies geslaagd. Node-tests gebruiken gemockte DOM/cache; geen volledige mobiele/browseracceptatietest. Test zelf op je telefoon met een refresh, als gelezen markeren, opnieuw openen en offline werken. Nieuwe meldingen en inhoudelijke wijzigingen blijven zichtbaar; leesstatus is apparaat/browsergebonden en kan verloren gaan als browsergegevens worden gewist.

### Resterende beperkingen

- Geen volledige garantie, geen informatie achter login/JS-only/CAPTCHA, geen PDF-inhoud, geen volledige historie, beperkte paginering/termijn en heuristische merk-/productmatching. NVWA kan waarschuwingen van bedrijven wel/niet overnemen; een waarschuwing kan ook alleen bij fabrikant/verkooppunt bekend zijn.
- Mogelijke dubbelen tussen verschillende bronnen (afzonderlijke URL's), ontbrekende/afwijkende merknamen of productcategorieën, historische terugroepacties die langer dan 90 dagen relevant blijven en rectificaties op oudere items kunnen handmatige review vragen. Oude waarschuwingen uit het bestaande JSON blijven bewaard.
- Geen automatische bevestiging/afmelding alleen op basis van tekst; gelezen betekent alleen door lezer gezien. Waarschuwingen voor gekozen voer blijven.
- Een homepage die bereikbaar is, is geen recallregister. De daadwerkelijke toegang en robotsregels worden iedere controle opnieuw nagegaan.

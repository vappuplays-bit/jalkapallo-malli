# jalkapallo-malli

Jalkapallon vedonlyöntimalli kulmille, laukauksille maalia kohti (SOT), laukauksille ja pelaajien laukaus- ja
SOT-vedoille. Mukana dataputki, tilastomallit, vertailu Unibetin (Kambi) kertoimiin, vetokortit, paperivedot ja
CLV-seuranta. Kaikki on ilmaista ja pyörii GitHub Actionsissa samalla tavalla kuin NHL-malli.

## Miten se toimii

1. **Data** (kaikki ilmaista, ei avaimia)
   - **football-data.co.uk:** 18 sarjaa, ottelutilastot (kulmat, laukaukset, SOT, rikkeet, kortit) ja kertoimet
     (avaus ja sulku: Pinnacle kesään 2025 asti, sen jälkeen Betfair Exchange ja markkinan keskiarvo). Kaudesta
     2026-27 alkaen mukana myös xG.
   - **Unibet (Kambi):** julkinen JSON-syöte. Ottelukohtaisesti 1X2, maalit, kulmat (yhteensä, joukkue, tasoitus),
     SOT ja laukaukset (ottelu, joukkue) sekä pelaajien laukaus- ja SOT-linjat. Samat kertoimet näkyvät Pafilla
     (Kambin `paf`-syöte, markkina FI).
   - **ESPN (julkinen JSON):** pelaajien ottelutilastot (minuutit, laukaukset, SOT) ja kokoonpanot kaikkiin
     kohdesarjoihin. Tulevan ottelun kokoonpano ilmestyy noin tunti ennen alkua. ESPN:n joukkuetilastot ovat
     samat kuin football-datan (tarkistettu 60 joukkue-ottelusta: SOT ja laukaukset 100 %, kulmat 98 %) ja
     samat kuin Kambin ratkaisussa käyttämä Opta-data.
2. **Voimasuhde:** kertoimista (1X2 + maalit yli/alle 2,5) lasketaan kummankin joukkueen markkinan hinnoittelema
   maaliodotus (Dixon–Coles-korjattu Poisson). Kulmamallin löydös oli, että joukkuekulmien ennustettavuus tulee
   lähes kokonaan voimasuhteesta, joten tämä on kaikkien tilastomallien tärkein syöte.
3. **Joukkuetilastomallit** (kulmat, SOT, laukaukset): painotettu ridge-Poisson-regressio. Selittäjinä
   markkinan maaliodotukset, sarjan ja kotikentän taso sekä joukkueen tyyli (hyökkäys ja puolustus), kutistettuna
   ja aikapainotettuna (puoliintumisaika 365 pv). Jakauma on negatiivinen binomijakauma ja koti/vieras-riippuvuus
   Gaussin kopula. Nousijat ja putoajat kantavat tyylinsä mukanaan (tunniste on maa + joukkue).
4. **Pelaajamalli:** pelaajan osuus joukkueen laukauksista hänen minuuteillaan, maalia kohti -osuus ja minuutit,
   kaikki kutistettuna pelipaikan keskiarvoon. Joukkueen laukausodotus tulee joukkuemallista. Vahvistetun
   kokoonpanon osuudet normalisoidaan, jolloin poissaolevan tähden laukaukset jakautuvat kentällä oleville.
5. **Markkinakerros** (samat säännöt kuin NHL-mallissa): mallin todennäköisyys yhdistetään kirjan
   marginaalittomaan hintaan. Arvovedolta vaaditaan EV-kynnys, osuma yli 50 %, kerroin enintään 2,50 ja
   enintään sallittu ero kirjaan. Pelaajavetoja ei lyödä ennen vahvistettua kokoonpanoa. Jokainen rivi saa
   arvion 1–10. Arvio 7–10 on arvoveto, 1–6 ei vetoa. Panos on ¼ Kelly, enintään 3 % kassasta (1 U = 1 %).
6. **Kirjanpito:** arvovedot kirjataan paperivetoina. Sulkukerroin ja CLV päivittyvät ennen ottelua, ja vedot
   ratkaistaan tilastoista. Linjaliiketesti mittaa, liikkuuko kirjan hinta mallin suuntaan (ei tarvitse vetoja).
   Kaikki marginaalinpoisto tehdään samalla menetelmällä kuin hinnoittelussa: kaksi- ja kolmisuuntaiset
   tarjoukset devigataan tarjouksen sisällä ja yksipuoliset linjat (SOT, laukaukset, pelaajavedot) NB-tikapuulla,
   jossa hajonta `k` sovitetaan kirjan omista linjoista. CLV raportoidaan kahdella tavalla: hinnan muutoksena
   (avauskerroin / sulkukerroin − 1) ja reilua sulkutodennäköisyyttä vastaan (avauskerroin × reilu sulku − 1).
   Näin CLV ei ole pelkkä marginaalioletus, ja sama rivi saa saman "reilun" hinnan sekä hinnoittelussa että
   seurannassa. Telegramin päiväviestiin lisätään vain varmimmat ehdolliset rivit (enintään 5): mallin osuma
   vähintään 60 %, kerroin 1,40–2,00 ja vaadittu kerroin enintään 10 % nykyistä markkinahintaa korkeampi.
   Muodossa "pelaa vain jos kerroin ≥ X". Jos markkina ei tarjoa vaadittua kerrointa, riviä ei ehdoteta – se on
   mallin ja markkinan erimielisyys, ei vetokohde. Koko lista on raportissa.

## Backtest (walk-forward, vain aiemmalla datalla)

18 sarjaa, raportointijakso 8/2023–11/2026 (22 054 ottelua). Viritys 8/2021–7/2023. Brier yli-vedolle,
pienempi on parempi.

| Markkina | Malli | Vain markkina | Sarjan keskitaso | 10 viime ottelua |
|---|---|---|---|---|
| Kulmat yhteensä yli 9,5 | **0,2445** | 0,2455 | 0,2474 | 0,2502 |
| Kotijoukkueen kulmat yli 4,5 | **0,2279** | 0,2287 | 0,2440 | 0,2417 |
| SOT yhteensä yli 8,5 | **0,2354** | 0,2355 | 0,2454 | 0,2430 |
| Kotijoukkueen SOT yli 3,5 | **0,2024** | 0,2025 | 0,2235 | 0,2177 |
| Laukaukset yhteensä yli 24,5 | **0,2290** | 0,2318 | 0,2423 | 0,2340 |
| Kotijoukkueen laukaukset yli 11,5 | **0,1995** | 0,2014 | 0,2291 | 0,2185 |

Rehellisesti:
- Joukkuemäärät (kulmat, SOT, laukaukset) ovat selvästi ennustettavia, ja signaali tulee pääosin markkinan
  voimasuhteesta. Joukkueen tyyli lisää jonkin verran laukauksiin ja hieman kulmiin, SOT:iin ei käytännössä mitään.
- Kokonaiskulmat ovat lähes ennustamattomia sarjan sisällä: korrelaatio toteumaan on noin 0,2.
- Vedonlyöjien yleisin tapa, 10 viime ottelun keskiarvo, on kulmissa huonompi kuin pelkkä sarjan keskitaso.
- Ilmaisessa datassa ei ole historiallisia kulma-, SOT- tai pelaajakertoimia, joten etua kirjaa vastaan ei voi
  todistaa backtestillä. Totuus selviää CLV:stä ja linjaliiketestistä. Pelaa oikealla rahalla vasta, kun
  keskimääräinen CLV on usean sadan vedon otoksella positiivinen.
- Kambin (Unibet, Paf) marginaalit 29.11.2026: 1X2 3–7 %, maalit 6–8 %, kulmat yhteensä ja joukkuekohtaiset noin 9 %,
  eniten kulmia 14–18 %, kulmatasoitus (1X2) noin 17 %. SOT-, laukaus- ja pelaajalinjoista tarjotaan vain yli-puoli,
  ja niiden hinnoista laskettu odotus on keskimäärin noin 6 % mallia korkeampi (yli-puolen "varjostus"). Siksi
  arvovetoja tulee Kambilta harvoin. Raportin "Reilut kertoimet" -taulukko kertoo alimman pelattavan kertoimen,
  jolla saman vedon voi lyödä muualta.
- Mahdollinen etu syntyy, jos kirjan kulma- tai SOT-linja on ristiriidassa sen omien pää­markkinoiden kanssa,
  jos sivumarkkina ei päivity päämarkkinan liikkeen tai kokoonpanouutisen jälkeen, tai jos pelaajalinja ei
  huomioi poissaoloja.

### Pelaajamalli (ESPN-data 7/2025–11/2026)

Aloittaneet kenttäpelaajat, raportointijakso 2/2026–11/2026 (89 693 pelaaja-ottelua), viritys 10/2025–1/2026.
Vertailu on vedonlyöjien tavallinen tapa: pelaajan 10 viimeisen aloituksen keskiarvo.

| Markkina | Malli Brier | 10 viime aloitusta | Malli logloss | Vertailu logloss | Toteuma |
|---|---|---|---|---|---|
| SOT yli 0,5 | **0,1719** | 0,1845 | **0,520** | 0,584 | 27,6 % |
| SOT yli 1,5 | **0,0585** | 0,0615 | **0,211** | 0,237 | 7,0 % |
| Laukaukset yli 0,5 | **0,2038** | 0,2162 | **0,593** | 0,636 | 57,7 % |
| Laukaukset yli 1,5 | **0,1628** | 0,1717 | **0,496** | 0,535 | 28,9 % |
| Laukaukset yli 2,5 | **0,0965** | 0,1016 | **0,316** | 0,342 | 13,6 % |

Kalibrointi on hyvä (SOT yli 0,5: mallin 0,35 → toteuma 0,35, 0,45 → 0,45, 0,60 → 0,59); välillä 0,15–0,31
malli yliarvioi noin 2 prosenttiyksikköä. Hajonta NB k = 8,1. Malli voittaa 10 ottelun keskiarvon selvästi, mutta
etua kirjaa vastaan tämäkään ei todista: pelaajalinjoista on tarjolla vain yli-puoli ja ne on varjostettu.

Toisto: `python scripts/backtest.py --what all` (Actions: backtest-työnkulku).

## Ajastus (UTC)

| Ajo | Aika | Mitä tekee |
|---|---|---|
| daily | 7.36 joka päivä | tulokset ja tilastot, ESPN-pelaajadata, vetojen ratkaisu, kertoimet 36 h eteen, ennusteet, joukkuemarkkinoiden vedot |
| pregame | la–su 10.48–19.48 tunnin välein, ma–pe 17.55 ja 19.05 | kertoimet 4 h eteen, kokoonpanot, pelaajavedot, sulkukertoimet, CLV, Telegram |
| backfill | käsin | football-data kaikki kaudet, ESPN-pelaajahistoria |
| backtest | käsin | walk-forward-testit |
| probe | käsin tai probe.txt-muutos | datalähteiden luotaus |

Ajon voi käynnistää myös muuttamalla tiedostoa `ops/<ajo>.txt` (daily, pregame, backfill, backtest, probe) ja
pushaamalla sen. Täytön parametrit luetaan tiedostosta `ops/backfill.txt` (esim. `espn_from=2025-07-15 budget=4800`).

Minuuttikulutus on arviolta 500–650 min/kk. GitHub Free sisältää yksityisille repoille 2 000 min/kk koko tilille
(NHL-malli käyttää noin 1 000). Ilman maksutapaa käyttö vain pysähtyy kiintiön täyttyessä, eli laskua ei voi
tulla. Jos ajastus jää väliin: `bash ops/ensure_run.sh pregame`.

### Ajastin (Google Apps Script)

GitHub ei käynnistä ajastettuja ajoja luotettavasti yksityisissä Free-repoissa (29.11.2026: NHL-repossa 3 ajoa
vuorokaudessa ja jopa 5 h myöhässä, tässä repossa ei yhtään). Siksi Google Apps Script -projekti **Malliajastin**
(omistajan Google-tilillä, lähdekoodi `ops/malliajastin.gs`) käynnistää kaikkien mallien (jalkapallo, NHL, CS2) ajot
GitHubin `workflow_dispatch`-rajapinnalla.

- Aikataulu on tiedostossa `config/ajastus.json` (UTC, cron-muoto). Skripti lukee sen tunnin välein ja tarkistaa
  viiden minuutin välein, onko jokin ajo erääntynyt. Muutos tiedostoon tulee voimaan tunnin sisällä.
- Työnkulkujen `schedule`-rivit on poistettu, jotta GitHubin satunnaiset myöhästyneet ajot eivät tuplaa ajoja.
- Token on skriptin ominaisuutena `GITHUB_TOKEN`: hienojakoinen, vain repot jalkapallo-malli, nhl-malli ja
  cs2-malli, oikeudet Actions: Read and write ja Contents: Read. Vanhenee 29.11.2027.
- Virheet: skriptin ominaisuus `VIIMEISIN_VIRHE` ja Apps Scriptin suoritusloki. Tarkistus: aja `tarkista()`.
- Vaihtoehto: `scripts/ajastin.py` synkronoi saman aikataulun cron-job.orgiin, jos Apps Script ei jostain syystä käy.

## Tulokset

Kaikki tuotettu data on `data`-haarassa:
- `reports/viimeisin.md` ja `reports/PÄIVÄ/raportti.md`: arvovedot vetokortteina, tarkista-lista, ottelut
- `reports/PÄIVÄ/linjat.csv`: kaikki hinnoitellut kerroinrivit
- `logs/bets.parquet`: paperivedot, sulkukertoimet, CLV ja tulokset
- `logs/kambi_unknown.parquet`: Kambin markkinat, joita malli ei vielä tunnista

Ennen 1.12.2026 kirjatut rivit käyttävät reilun sulun osalta vanhaa 8 %:n marginaalioletusta; niiden `clv`
(hinnan muutos) on laskettu jälkikäteen samalla kaavalla kuin uusien rivien.

## Valinnaiset lisät (ilmaisia, vaativat oman tunnuksen)

- **Telegram-hälytykset:** luo botti (@BotFather → /newbot) ja hae chat id. Lisää repon asetuksiin
  (Settings → Secrets and variables → Actions) `TELEGRAM_TOKEN` ja `TELEGRAM_CHAT_ID`.
- **Pinnacle vertailukohdaksi:** ilmainen OddsPapi-avain (250 pyyntöä/kk) salaisuudeksi `ODDSPAPI_KEY`.
  Pinnacle hinnoittelee kulmat kaikissa isoissa sarjoissa. Historiallisten kertoimien haku ei OddsPapin mukaan
  kuluta kiintiötä, joten sillä voi testata kulmamallin Pinnaclen sulkulinjoja vastaan.
- **Tarkempi ajastus:** cron-job.org (ilmainen) voi käynnistää pregame-ajon täsmälleen tunti ennen jokaista
  alkua GitHubin API:n kautta, jos GitHubin oma ajastus viivästyy.

## Paikallinen ajo

```bash
pip install -r requirements.txt
git clone -b data --depth 1 https://github.com/vappuplays-bit/jalkapallo-malli.git data
python scripts/run.py --odds --predict        # ennusteet ja raportti data/reports-hakemistoon
python -m pytest tests/
```

Lähteiden ehdot: football-data.co.uk:n data on ilmaista henkilökohtaiseen käyttöön. ESPN:n ja Kambin
syötteet ovat dokumentoimattomia julkisia rajapintoja, joita käytetään kohtuullisella tahdilla. FotMobia ei
käytetä, koska se pyytää automaattisia hakijoita välttämään rajapintojaan.

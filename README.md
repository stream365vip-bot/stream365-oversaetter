# stream365-oversaetter

Et lille program, der sørger for, at film og serier uden danske undertekster får en dansk oversættelse af høj kvalitet.

## Hvad gør programmet?

Hvert kvarter gør programmet dette:

1. Spørger Bazarr, hvilke film og afsnit der mangler danske undertekster.
2. Vælger kun:
   - film og serier/sæsoner, som nogen har ønsket via **Seerr** (programmet spørger Seerr direkte), og
   - film med mærket **oversaet** i Radarr og afsnit af serier med mærket **oversaet** i Sonarr, og
   - alt, der er importeret efter `TRANSLATE_ALL_SINCE` (trin C1 – nye titler uden sprogprofil får profilen i Bazarr).
3. Springer over, hvis der allerede findes danske undertekster (som fil eller inde i videoen).
4. Springer over, hvis titlen har **dansk lyd** (dansk originalsprog eller et dansk lydspor i filen) – der skal ingen tekst til (trin B9).
5. Sørger for en **gyldig søgning**: beder Bazarr søge efter dansk til netop det emne og tjekker, at ingen af Bazarrs undertekst-tjenester var sat på pause lige før eller lige efter. Fandt søgningen dansk, er der intet at gøre.
6. Ligger titlen på en **dansk streamingtjeneste**, venter den først nogle dage på en officiel dansk tekst (trin B9).
7. Fandt en gyldig søgning ikke dansk, og findes der en engelsk tekst, **oversætter programmet selv** med Claude (standard Opus 5.5, `TRANSLATE_MODE=direct`):
   - Den engelske tekst hentes: en ekstern `.en.srt` læses direkte, et indlejret engelsk tekstspor trækkes ud af videoen med ffmpeg (helst SDH/HI, aldrig forced). Billedbaserede spor (PGS/VobSub) springes over.
   - Teksten oversættes i bidder af 50 replikker med sammenhæng (som i testtilstanden `oversaet-test`). Afviser modellen en bid (refusal) også efter halvering, prøves den med `FALLBACK_MODEL` (standard Sonnet 5.5). Lykkes det heller ikke, beholder de replikker den engelske tekst, og det står tydeligt i loggen.
   - **Gratis kontrol** af hver replik (engelske rester, norske/svenske ord, kendte forkerte ord som "bestie" og "please", for lange linjer, manglende tal osv.). De flagede replikker (højst `MAX_FIX_LINES`, standard 60) rettes i **ét ekstra kald** med 2 nabolinjer på hver side.
   - Kreditlinjen sættes ind, og filen **uploades til Bazarr** (samme kald som Upload-knappen). Så registrerer Bazarr teksten, kører sync/Sub-Zero og kan senere udskifte den. Fejler uploaden, skriver programmet selv `<videonavn>.da.srt` ved siden af videoen og beder Bazarr om "scan disk".

   Er der heller ingen engelsk tekst, beder programmet Bazarr søge efter engelsk (se "Ingen engelsk tekst" nedenfor).
8. Husker i en lille database, hvad der er lavet, så intet bliver søgt eller oversat to gange.

Med `TRANSLATE_MODE=lingarr` kører det gamle flow: Bazarr oversætter med Lingarr og Claude Haiku, og programmet laver bagefter kontrol, korrektur med korrekturmodellen (`PROOFREAD_*`) og kreditlinje. Det er beholdt, så vi kan rulle tilbage.

Programmet ændrer ingen indstillinger i Bazarr, Lingarr, Radarr, Sonarr eller Seerr, sletter aldrig filer og rører kun den nye danske undertekstfil. Ud over at aflevere den danske tekst beder det kun Bazarr om tre ting: at søge efter dansk (eller engelsk, når der hverken er dansk eller engelsk) til et bestemt emne, at synkronisere med Radarr/Sonarr, når der er kommet noget nyt med mærket **oversaet**, som Bazarr ikke kender endnu (højst én gang pr. runde), og at scanne disken for ét emne (hvis uploaden fejlede, hvis Bazarr mærkede vores tekst som HI, eller én gang, når der ingen engelsk kilde er – trin B8). Ved et HI-mærke omdøbes vores egen danske fil fra `.da.hi.srt` til `.da.srt`.

Udgifterne til Claude har et loft (`MONTHLY_BUDGET_USD`, standard 5 dollars om måneden). I direct-tilstand betales hele oversættelsen herfra: når loftet er nået, startes der ingen nye oversættelser, før der er budget igen (en oversættelse, der er i gang, gøres færdig). I lingarr-tilstand gemmes Haikus oversættelse uden korrektur, når loftet er nået.

## Installation

Alle kommandoer køres på serveren.

```bash
# 1. Hent programmet
sudo git clone https://github.com/stream365vip-bot/stream365-oversaetter.git /opt/oversaetter
cd /opt/oversaetter

# 2. Lav mappen til databasen
sudo mkdir -p /opt/oversaetter/data
sudo chown -R 1000:1000 /opt/oversaetter/data

# 3. Lav mappen til nøglerne til testtilstanden oversaet-test (DeepSeek og Gemini).
#    Filerne skal findes, før containeren startes - ellers laver Docker en mappe i stedet.
#    Tomme filer er i orden: så virker driften som normalt, og kun oversaet-test melder, at nøglen mangler.
sudo mkdir -p /opt/oversaetter/secrets
#    tmdb_api_key.txt er valgfri (filmkontekst fra TMDB, se "Bedre og hurtigere oversættelse").
#    plex_token.txt er valgfri (Plex scanner mappen efter upload, se "Trin B4g").
#    feed_token.txt er valgfri (færdige oversættelser sendes til appen, se "Trin B7").
#    qbittorrent.txt er valgfri ("bruger:kode" til download-hastigheden i serverstatus, se "Trin B11").
sudo touch /opt/oversaetter/secrets/deepseek_api_key.txt /opt/oversaetter/secrets/gemini_api_key.txt \
  /opt/oversaetter/secrets/tmdb_api_key.txt /opt/oversaetter/secrets/plex_token.txt \
  /opt/oversaetter/secrets/feed_token.txt /opt/oversaetter/secrets/qbittorrent.txt
sudo chown 1000:1000 /opt/oversaetter/secrets/*.txt
sudo chmod 600 /opt/oversaetter/secrets/*.txt

# 4. Lav din egen indstillingsfil
sudo cp .env.example .env
sudo nano .env
```

## Sådan udfylder du .env

Åbn `.env` og udfyld disse felter (resten kan blive stående):

| Felt | Hvor finder jeg det? |
|---|---|
| `BAZARR_API_KEY` | Bazarr → Settings → General → Security → API Key |
| `RADARR_API_KEY` | Radarr → Settings → General → API Key |
| `SONARR_API_KEY` | Sonarr → Settings → General → API Key |
| `SEERR_URL` | Adressen på Seerr på Docker-netværket, fx `http://seerr:5055` |
| `SEERR_API_KEY` | Seerr → Settings → General → API Key |

Anthropic-nøglen skal **ikke** skrives i `.env`. Programmet læser den fra Lingarrs fil `/opt/lingarr/secrets/anthropic_api_key.txt`.

Gem filen i nano med `Ctrl+O`, `Enter`, og luk med `Ctrl+X`.

## Start og stop

```bash
cd /opt/oversaetter

# Start (første gang og efter opdatering)
sudo docker compose up -d --build

# Stop
sudo docker compose down

# Genstart (fx efter ændring i .env)
sudo docker compose up -d
```

## Se loggen

```bash
sudo docker logs -f oversaetter
```

Tryk `Ctrl+C` for at stoppe visningen (programmet kører videre). Hver linje er én hændelse, fx:

```
2026-10-17 20:15:00 INFO Søger nu efter dansk til Ny film (Seerr, ingen gyldig søgning endnu)
2026-10-17 20:15:40 INFO Bazarr melder 4 film og 9 afsnit på wanted-listen (heraf 4 film og 2 afsnit uden dansk)
2026-10-17 20:15:40 INFO Eksempel: Ny film - søger nu (Seerr)
2026-10-17 20:15:40 INFO Eksempel: Filmnavn - gyldig søgning fandt ikke dansk - oversætter (Seerr, ekstern engelsk: Filmnavn.en.srt)
2026-10-17 20:15:40 INFO Eksempel: Anden film - gyldig søgning fandt dansk - intet at gøre
2026-10-17 20:15:40 INFO Eksempel: Tredje film - venter: OpenSubtitles er sat på pause til ca. kl. 22:30
2026-10-17 20:15:40 INFO Eksempel: Serie 1x02 - ikke Seerr-ønske og mangler mærket oversaet
2026-10-17 20:15:40 INFO Runde: 6 mangler dansk, 1 oversættes, 1 søgt nu, 1 venter, 1 fandt dansk ved søgning, 1 ikke valgt, ..., 0 fejl ved opslag, 0 ukendt i Bazarr
2026-10-17 20:15:40 INFO Gyldig søgning fandt ikke dansk - oversætter Filmnavn selv (Seerr) med claude-opus-5-5 (effort medium): 1412 replikker fra ekstern engelsk: Filmnavn.en.srt
2026-10-17 20:18:31 INFO Rettelsesrunde: 19 af 23 flagede replikker rettet
2026-10-17 20:18:33 INFO Uploadet til Bazarr: Filmnavn.da.srt (Bazarr registrerer teksten)
2026-10-17 20:18:33 INFO Færdig: Filmnavn - model: claude-opus-5-5, replikker: 1412, flag: 23, rettelser: 19, flag efter: 4, beholdt engelsk: 0, fallback-model: 0, pris: 1.2800 USD, tid: 2 min 53 s, uploadet til Bazarr, kreditlinje indsat
2026-10-17 20:19:51 INFO Bazarr har synkroniseret den danske tekst til Filmnavn mod lyden (/mnt/unionfs/Media/Movies/Film/Filmnavn (2026)/Filmnavn.da.srt)
```

Hver runde viser først Bazarrs egne tal og op til 5 eksempler på, hvorfor noget blev valgt eller fravalgt. Ser du

- `Bazarr melder ingen film eller afsnit, der mangler dansk` – tjek at dansk er med i sprogprofilen i Bazarr.
- `Bazarr svarede med HTTP 401` (eller Radarr/Sonarr/Seerr) – API-nøglen i `.env` er forkert.
- `Bazarr svarede ikke inden for ... (timeout)` eller `kunne ikke forbinde` – adressen i `.env` er forkert, eller tjenesten kører ikke.
- `venter: OpenSubtitles er sat på pause til ca. kl. 22:30` – Bazarr har sat en undertekst-tjeneste på pause (for mange kald, nede eller kvote brugt). Der søges og oversættes ikke, før alle aktiverede tjenester er tilbage. Andre grunde i loggen: `venter på at søgning bliver færdig` (Bazarr arbejder stadig på søgningen) og `søgningen tæller ikke` (en tjeneste blev sat på pause under søgningen).
- `OpenSubtitles har været sat på pause i over 24 timer - overvej at slå den fra i Bazarr` – tjenesten blokerer alle nye oversættelser. Slå den fra i Bazarr under Settings → Providers, eller ret årsagen (fx login eller kvote).

## Prøvetilstand (DRY_RUN)

Programmet starter i prøvetilstand (`DRY_RUN=true`). Så læser det kun (tjenestestatus, wanted-listen, Seerr og mærker) og skriver i loggen, hvad det **ville** gøre ("ville søge nu", "ville oversætte 1412 replikker med claude-opus-5-5", "ville bede Bazarr synkronisere") – det beder ikke Bazarr søge, synkronisere eller oversætte, kalder ikke Claude, uploader intet og skriver ingen filer. I direct-tilstand læses den engelske tekst dog (også med ffmpeg ved indlejrede spor), så antallet af replikker kan tælles.

Når loggen ser rigtig ud, slår du prøvetilstanden fra:

1. Åbn `.env`: `sudo nano /opt/oversaetter/.env`
2. Ret linjen til `DRY_RUN=false`
3. Gem og genstart: `sudo docker compose up -d`

## Testtilstand: prøv efterbehandlingen på to filer

Du kan prøve kontrollen, korrekturen og kreditlinjen på en engelsk og en dansk undertekstfil – uden at noget andet bliver rørt. Resultatet skrives til en **ny** fil, og der laves en kort rapport.

```bash
sudo docker exec oversaetter python -m oversaetter test \
  --en "/mnt/unionfs/Media/Movies/Film (2024)/Film.en.srt" \
  --da "/mnt/unionfs/Media/Movies/Film (2024)/Film.da.srt" \
  --out "/data/film-test.da.srt"
```

Resultatet ligger derefter i `/opt/oversaetter/data/film-test.da.srt` og rapporten i `/opt/oversaetter/data/film-test.da.srt.rapport.txt`. Rapporten viser korrekturmodellen, antal fejl før og efter, antal rettelser fra korrektur og prisen. Prisen tæller med i månedens budget.

## Testtilstand: oversæt en hel fil

`oversaet-test` oversætter en hel engelsk undertekstfil direkte med en model – **uden** Lingarr og **uden** korrektur – så modeller kan sammenlignes i én gennemgang (se beslutningen 18.10.2026 nedenfor). Driften bliver ikke rørt: ingen database, intet budget, ingen kreditlinje, og der skrives kun til `--out`.

```bash
sudo docker exec oversaetter python -m oversaetter oversaet-test \
  --en "/mnt/unionfs/Media/Movies/Film (2024)/Film.en.srt" \
  --out "/data/film-deepseek.da.srt" \
  --provider deepseek --model deepseek-v4-pro
```

- `--provider`: `anthropic`, `deepseek` eller `gemini`.
- `--model`: fx `claude-sonnet-5-5`, `claude-opus-5-5`, `deepseek-v4-pro`, `deepseek-flash` eller `gemini-3.8-flash`.
- `--effort low|medium|high`: grundighed (Anthropic, standard medium; Gemini kun hvis angivet; bruges ikke hos DeepSeek).
- `--batch 50`: antal replikker pr. bid.
- `--prompt v3|v4`: instruksen (standard v3).
- `--context on|off`: filmkontekst fra TMDB (kræver `--tmdb-id` og TMDB-nøglen; standard off).
- `--tmdb-id 12345`: TMDB-id til konteksten uden Radarr-opslag (`tv:12345` for en serie).
- `--glossary on|off`: ordliste pr. film før bidderne (standard off).
- `--parallel 4`: så mange bidder samtidig (standard 1).
- `--hi on|off`: rens en hørehæmmede-tekst (HI/SDH) for lydbeskrivelser, musiklinjer og talernavne før bidderne (standard on, se trin B4).
- `--vis-kontekst`: skriv filmkonteksten og ordlisten (termer, tiltaler og tone) øverst i rapporten, så man kan se, hvad modellen fik (trin B4d).
- `--batch-api`: send bidderne som én Anthropic Message Batch (50 % rabat på alle tokens, også prompt-cachens) i stedet for direkte kald (trin B5, standard fra). Kun med `--provider anthropic`; med andre providers stopper testen med en besked. Ordlisten og bid 1 laves direkte som før, så bid 2 og frem har kontekst og glossary-par fra bid 1 (som `--parallel`). Resten sendes samlet med samme instruks, prompt-cache, JSON-skema, effort og max_tokens. Scriptet spørger hvert 30. sekund og logger ventetiden hvert 5. minut. En bid, der fejler i batchen, mangler i svarene eller ikke består kontrollen (manglende numre, ugyldig JSON, tomme linjer, refusal/max_tokens), oversættes bagefter direkte med den sædvanlige logik (genforsøg, halvering, fallback-model). Rapporten viser `Batch: N bidder sendt, M lykkedes, K oversat direkte bagefter, ventetid …` og prisen delt i batch og direkte. Driften bruger samme flow med `BATCH_API=true` (se "Trin B6" under Indstillinger og beslutninger).
- `--batch-timeout 90`: så mange minutter ventes der på batchen (standard 90). Udløber tiden, aflyses batchen, og de bidder, der ikke nåede at blive færdige, oversættes direkte.
- Mens der ventes, logges hvert spørgsmål til Anthropic på INFO med status og tællerne (i gang, lykkedes, fejlet …), så man kan se, at scriptet lever. Hvert opslag har en hård grænse på 60 sekunder uden SDK-genforsøg; et opslag, der hænger eller fejler, logges som en advarsel, og der spørges igen 30 sekunder senere.
- `--batch-id msgbatch_…`: send ingen ny batch, men hent svarene fra en eksisterende (fx en, der allerede er betalt, men hvor kørslen blev afbrudt). Ordlisten og bid 1 laves direkte som ved `--batch-api`; bidder, der mangler eller fejler i den hentede batch, oversættes direkte. Brug samme fil, `--batch`, `--prompt` og kontakter som kørslen, der sendte batchen – svarene kontrolleres på replik-numrene, så en forkert batch giver direkte oversættelse i stedet for forkert tekst. Kan ikke bruges sammen med `--batch-api`, og kun med `--provider anthropic`. Rapporten skriver, at batchprisen allerede er betalt.

Eksempel med alle forbedringer slået til:

```bash
sudo docker exec oversaetter python -m oversaetter oversaet-test \
  --en "/mnt/unionfs/Media/Movies/Film (2024)/Film.en.srt" --out "/data/film-v4.da.srt" \
  --provider anthropic --model claude-opus-5-5 \
  --prompt v4 --context on --tmdb-id 12345 --glossary on --parallel 4
```

Sådan virker den: filen oversættes i bidder af 50 replikker. Hver bid får de 5 foregående replikker med deres færdige danske oversættelse, de 3 næste engelske replikker og op til 30 tidligere par med navne og faste udtryk med som kontekst, så oversættelsen hænger sammen og bliver ensartet. Instruksen er Lingarr-prompten v3 (regel 1-15) tilpasset til bidder. Svarer modellen ikke med præcis de rigtige numre, prøves bidden én gang mere, derefter delt i to (25+25). Mangler der stadig replikker, beholder de den engelske tekst, og det står i loggen.

Bagefter køres den gratis kontrol (altid med de skarpere flag, så v3 og v4 kan sammenlignes), og rapporten skrives på skærmen (vil du gemme den, så tilføj `> /opt/oversaetter/data/rapport.txt` uden for `docker exec`-anførselstegnene). Rapporten viser model, provider, kontakterne, filmkontekst, ordlistens størrelse og pris, antal replikker og bidder (og fjernede replikker med kun fyldlyde), tokens ind/ud (og prompt-cachens læsninger/skrivninger), pris, tid, antal rettelsesflag fra kontrollen med eksempler, antal informationsflag (fx `reading_speed`, som ikke ville blive sendt til rettelse) og antal replikker, der faldt tilbage til engelsk. Priserne pr. model står i `MODEL_PRICES` i `oversaetter/config.py`; ukendte modeller giver "pris ukendt".

Nøgler:

| Provider | Fil på serveren |
|---|---|
| anthropic | `/opt/lingarr/secrets/anthropic_api_key.txt` (samme som driften) |
| deepseek | `/opt/oversaetter/secrets/deepseek_api_key.txt` |
| gemini | `/opt/oversaetter/secrets/gemini_api_key.txt` |
| TMDB (kontekst, valgfri) | `/opt/oversaetter/secrets/tmdb_api_key.txt` |
| Plex (scanning efter upload, valgfri) | `/opt/oversaetter/secrets/plex_token.txt` |
| Appens backend (feed og serverstatus, valgfri) | `/opt/oversaetter/secrets/feed_token.txt` |
| qBittorrent (serverstatus, valgfri, `bruger:kode`) | `/opt/oversaetter/secrets/qbittorrent.txt` |

Skriv nøglen i filen med `sudo nano` (kun nøglen, én linje). Mangler en nøgle, stopper kun testtilstanden med en dansk besked – driften kører videre.

## Kør en film forfra: glem

`glem` sletter filmens række i databasen (med dens gemte ordliste), så næste runde behandler den, som om den var ny (trin B4f). Bazarr og filerne røres ikke – en dansk fil, der allerede ligger ved filmen, bliver liggende, og så ser næste runde blot, at der er dansk. Slet den danske fil i Bazarr først, hvis filmen skal oversættes igen.

Hvilke titler `glem` må slette (trin B8):

| Status | glem |
|---|---|
| `fejlet`, `sprunget_over`, `ikke_muligt` | slettes uden flag |
| alle andre (`faerdig`, `forsoeg_igen`, `i_gang`, `soeger`, `soegt`, `mangler_engelsk`, `venter_paa_dansk`) | kun med `--alle` – ellers afvises det med en forklaring, så fx en færdig titel ikke slettes ved en fejl og oversættes igen for penge |

```bash
sudo docker exec oversaetter python -m oversaetter glem "Idiots"
sudo docker exec oversaetter python -m oversaetter glem 12345      # TMDB-id (slås op i Radarr)
sudo docker exec oversaetter python -m oversaetter glem movie:12   # nøglen fra loggen
sudo docker exec oversaetter python -m oversaetter glem "Idiots" --alle   # uanset status, også færdig
```

`glem` på en titel, der venter på dansk (trin B9), nulstiller ventetiden: næste runde begynder den forfra.

Loggen viser, hvad der blev slettet. Passer titlen på flere rækker, slettes intet, og nøglerne vises.

## Indstillinger og beslutninger

- **Hvornår der oversættes** (besluttet af Jesper 17.10.2026). Erstatter de gamle regler med ventetider på 30 min (Seerr), 48 t (mærket) og 24 t (første gang set):
  1. Kunder ønsker film og serier i Seerr. Seerr sætter kundens Plex-brugernavn som mærke i Radarr/Sonarr, men det mærke bruges ikke af programmet. Programmet spørger Seerr direkte, om noget er ønsket.
  2. Seerr-ønsker (film og serier/sæsoner): Bazarr søger først efter dansk tekst. Finder en gyldig søgning ingen dansk tekst, oversættes der straks.
  3. Film med Radarr-mærket **oversaet** og serier med Sonarr-mærket **oversaet**: samme regel. Der søges straks og oversættes straks, hvis en gyldig søgning ikke finder dansk. Ingen ventetid på 48 timer.
  4. Der oversættes **aldrig** uden en gyldig søgning. En søgning er kun gyldig, hvis ingen af Bazarrs aktiverede undertekst-tjenester var sat på pause (throttled, nede, kvote overskredet) hverken lige før eller lige efter søgningen.

  Har en tjeneste været sat på pause i over 24 timer i træk, skrives en advarsel i hver runde. Der oversættes stadig ikke. `SEERR_DELAY_MINUTES`, `TAG_DELAY_HOURS` og `FIRST_SEEN_DELAY_HOURS` bruges ikke længere. Står de i `.env`, ignoreres de (med én INFO-linje ved start).
- **Ingen engelsk tekst** (besluttet af Jesper 17.10.2026):
  1. Som før: først en gyldig søgning efter dansk. Finder den dansk, er emnet færdigt.
  2. Finder den ikke dansk, og der er ingen brugbar engelsk tekstkilde (ekstern .srt eller indlejret tekstspor), beder programmet først Bazarr om "Scan Disk" for emnet (én gang pr. titel, trin B8) og tjekker igen. Er der stadig ingen, beder programmet Bazarr søge efter **engelsk** (samme kald, `language=en`) med de samme regler om tjenester på pause før og efter søgningen.
  3. Findes der engelsk efter søgningen, oversættes der straks.
  4. Findes der stadig ikke engelsk, springes emnet over. Programmet tjekker dog hver runde (uden ny søgning), om der er dukket en engelsk tekst op, fx fordi Bazarr selv har hentet en, eller du har hentet en manuelt. Gør der det, oversættes der straks. En ny søgning efter engelsk startes tidligst 24 timer efter den forrige.

  I loggen ser det fx sådan ud: `Søger nu efter engelsk til X (ingen dansk og ingen engelsk kilde)` og `Engelsk fundet til X - oversætter`. Søgninger efter engelsk tæller med i `MAX_SEARCHES_PER_ROUND`. I prøvetilstand søges der heller ikke efter engelsk.
- **Søgninger**: Programmet venter højst `SEARCH_TIMEOUT_MINUTES` (standard 10) på Bazarrs søgning. Bliver den ikke færdig, ses der på den igen i næste runde. Der startes højst `MAX_SEARCHES_PER_ROUND` (standard 10) nye søgninger pr. runde, så tjenesterne ikke bliver overbelastet, når mange emner kommer på én gang.

- **Korrekturmodel (kun TRANSLATE_MODE=lingarr): Claude Opus 5.5 med effort medium** (`PROOFREAD_MODEL=claude-opus-5-5`, `PROOFREAD_EFFORT=medium`, pris 4/20 USD pr. million tokens ind/ud). Valgt efter test på *Do Not Enter* (2026):

  | Model | Rettelser | Pris | Vurdering |
  |---|---|---|---|
  | Sonnet, medium | 61 | 0,16 USD | ca. 8/10 |
  | Sonnet, high | – | – | ikke bedre end medium |
  | **Opus, medium** | 106 | 0,54 USD | ca. 8,5-9/10 |

  Opus rettede negationer, "either way", manglende småord og engelske ord, som Sonnet lod stå. Vil du spare, kan du sætte `PROOFREAD_MODEL=claude-sonnet-5-5` og priserne til 2/10.
- **Kreditlinje på to linjer** (valgt af Jesper 17.10.2026). Standard i `.env`:

  ```
  CREDIT_TEXT='Oversat til dig af\n<font color="#58D9AE">≋ </font><b>Stream<font color="#58D9AE">365</font></b>'
  ```

  `\n` (backslash + n) bliver til et linjeskift i undertekstfilen. Farven #58D9AE er mint fra Stream365-logoet (appens `--color-accent`). Er `CREDIT_TEXT` tom, sættes der ingen kreditlinje ind. Kreditlinjen bliver hverken flaget af kontrollen eller rettet af korrekturen.
- **Kendte forkerte ord**: Den gratis kontrol flager replikker med ord, der før er set forkert (bestie, bestien, menneskebestie, menneskebestien, uansett, please, sweetheart, prank, llige, here). Listen kan udvides med `KNOWN_BAD_WORDS` i `.env`. Låneordene okay, hey, wow, yo, cool, nice, shit, fuck og bro flages aldrig.

- **Oversættelse direkte med Opus 5.5, uden Lingarr og uden korrektur** (besluttet 18.10.2026). Fire modeller blev testet i én gennemgang på *Do Not Enter* med `oversaet-test`:

  | Model | Vurdering | Pris | Tid |
  |---|---|---|---|
  | **Opus 5.5 direkte** | 9/10 | 0,56 USD | 3 min |
  | DeepSeek V4 Pro | 8/10 | 0,35 USD | 25 min (pga. tænkning) |
  | Sonnet 5.5 | 7,5-8/10 | 0,28 USD | – |
  | Gemini 3.8 Flash | ubrugelig pga. kvote | – | – |

  Valgt: Opus 5.5 direkte, ingen korrektur af hele filen – kun en lille rettelsesrunde for de replikker, den gratis kontrol flager. Lingarr er taget ud af kæden. Forventet pris ca. 9 kr. pr. lang film mod ca. 14 kr. før (Haiku via Lingarr + Opus-korrektur).

  Indstillinger: `TRANSLATE_MODE=direct|lingarr` (standard `direct`; `lingarr` = det gamle flow, så vi kan rulle tilbage), `TRANSLATE_MODEL` (standard `claude-opus-5-5`), `TRANSLATE_EFFORT` (standard `medium`), `FALLBACK_MODEL` (standard `claude-sonnet-5-5`) og `MAX_FIX_LINES` (standard 60). `TRANSLATE_TIMEOUT_MINUTES` (standard 45) er den samlede tidsgrænse for ét emne; hvert kald til Claude har desuden en grænse på 10 minutter og ffmpeg på 15 minutter. `PROOFREAD_*`-indstillingerne bruges ikke i direct-tilstand (står de i `.env`, skrives én INFO-linje ved start). Tokens ind/ud registreres i budgettet med priserne for den model, der faktisk blev brugt (`MODEL_PRICES` i `oversaetter/config.py`).

  Aflevering til Bazarr 1.6.2: `POST /api/movies/subtitles?radarrid=<id>` for film og `POST /api/episodes/subtitles?seriesid=<id>&episodeid=<id>` for afsnit, multipart med `file`, `language=da`, `forced=false` og `hi=false` – præcis som Bazarrs Upload-knap. Bazarr lægger uploaden i sin jobkø, gemmer filen som `<videonavn>.da.srt` og kører sync/Sub-Zero. Programmet venter op til 3 minutter på, at filen er gemt. Ellers (eller ved en HTTP-fejl) skriver det selv filen og kalder `PATCH /api/movies?radarrid=<id>&action=scan-disk` (afsnit: `PATCH /api/series?seriesid=<id>&action=scan-disk`). Den færdige fil gemmes også i `/opt/oversaetter/data/direkte/`.
- **Testtilstand til modelsammenligning** (besluttet 18.10.2026): `oversaet-test` oversætter en hel engelsk fil i bidder med sammenhæng, uden Lingarr og uden korrektur. Formålet er at sammenligne modeller (Anthropic, DeepSeek og Gemini) i én gennemgang for at se, om vi kan droppe Lingarrs linje-for-linje-oversættelse og Opus-korrekturen. Beslutningen er taget (se ovenfor), og driften bruger nu samme oversættelse.

- **Bedre og hurtigere oversættelse** (besluttet 18.10.2026). Opus direkte giver 9/10 (*Just Play Dead*: 1.775 replikker, 9 min, 1,59 USD). Målet er 9,5 og under 3 min via:

  1. **Filmkontekst** (`CONTEXT=on`): titel, år, genre, aldersgrænse, originalsprog/land, handling (dansk hvis den findes) og op til 15 roller med køn i systeminstruksen. Kilder: Radarr/Sonarr (ingen ny nøgle) og, hvis `/opt/oversaetter/secrets/tmdb_api_key.txt` (eller `TMDB_API_KEY`) findes, TMDB (dansk handling, rolleliste med køn, for serier også afsnittets titel og handling). Fejler et opslag, oversættes der uden kontekst med en WARNING.
  2. **Ordliste pr. film** (`GLOSSARY=on`): ét kald før bidderne med hele den engelske tekst (højst 30.000 tokens, ellers de første 2/3) giver navne, kælenavne, steder, gentagne udtryk/slang med dansk oversættelse, tiltale (du/De) og tone – højst 60 termer. Ordlisten står i systeminstruksen for alle bidder (og caches), gemmes i databasen og genbruges i senere afsnit af samme serie. Prisen tæller med i budgettet.
  3. **Prompt v4** (`PROMPT_VERSION=v4`): v3 med prioritering ved modstrid (betydning, linjelængde, naturligt dansk, stil), "man" for generelt "you", sammensatte ord i ét ord, småt i ugedage/måneder/nationaliteter/sprog, anglicismer, fyldlyde udelades (replikker med kun fyldlyde fjernes fra filen), ensartet tiltale, fremmedsprog bevares og ordlisten bruges konsekvent. Hos DeepSeek/Gemini bedes modellen tænke først.
  4. **Skarpere kontrol** (med v4): nye flag `compound_space`, `generic_you`, `capitalized_weekday`, `english_word`, `reading_speed` (over `READING_SPEED_MAX` tegn/s, standard 25, og kun hvis den danske tekst ikke er kortere end den engelske – kun et informationsflag, se trin B2 nedenfor) og `inconsistent_term` (afviger fra ordlisten). `identical_to_english` flager ikke længere navne fra ordlisten, tal, enkelte ens ord (Stop, Okay ...) eller andre fremmedsprog. Flagede replikker går til rettelsesrunden som før.
  5. **Parallelle bidder** (`PARALLEL=4`): op til så mange bidder sendes samtidig, i rækkefølge og med samme retry-regler. De danske "foregående" linjer sendes kun, når de er færdige; ensartethed sikres af ordlisten. Tidsgrænsen gælder stadig, og fejl i én bid stopper ikke de andre.

  Søgereglerne, udvælgelsen, uploaden til Bazarr, kreditlinjen og budgettet er uændrede.

- **Trin B2: rettelser efter test14/test15** (18.10.2026). Prompt v4 gav ca. 9/10 på *Do Not Enter* både serielt (test14) og med `PARALLEL=4` (test15) – parallel kostede ikke kvalitet. Derfor:

  1. **`reading_speed` er kun et informationsflag**: grænsen er hævet til `READING_SPEED_MAX` (standard 25 tegn/s). Flaget tælles i rapporten og loggen ("informationsflag"), men sendes aldrig i rettelsesrunden – test14 gav 104 af 106 flag her, næsten alle på korte replikker, hvor det er filmens timing og ikke oversættelsen, der er problemet. Listen `INFO_FLAGS` i `oversaetter/checks.py` kan udvides med flere flag.
  2. **Flere engelske slangord flages** (`english_word`): fx bitch(es), dude, nobody/nobodies, crew, bossman, boss, Mr./Mrs., miss, sir, ma'am, buddy, guys, girl og "Man" som udbrud ("Man, det er koldt."). ", mand", ", man", "Man ved aldrig", cool, bro, nice, okay, awesome og vibe må stå. Prompt v4 har fået en fast oversættelsesliste (bitch → kælling, bitches → kællinger, dude → mand/makker, nobody/nobodies → et nul/nuller, crew → bande/hold, bossman → chefen, Mr./Mrs. → hr./fru, guys → folkens/venner, keep shooting → bliv ved med at skyde), "Oh my God"/"Jesus" → altid "Åh gud", og en regel om ja-svar på negative spørgsmål ("Definitely." → "Nej, slet ikke."/"Helt sikkert.", ikke "Bestemt ikke.").
  3. **Tomme fyldlyde uden genforsøg**: består den engelske replik kun af fyldlyde/interjektioner (uh, um, hmm, mm-hmm, oh, ah, huh, ugh, ooh …), må svaret være tomt – eller mangle – uden at bidden sendes igen. Replikken fjernes fra filen. Tomme svar på replikker med rigtige ord prøves igen som før.
  4. **Prompt-cache** (`PROMPT_CACHE=true`, standard): systeminstruksen (v4 + filmkontekst + ordliste) sendes som én blok med `cache_control: ephemeral`, så bid 2 og frem læser den fra Anthropics cache. Cache-læsninger koster 10 % og cache-skrivninger 125 % af inputprisen, og begge tælles med i prisen og budgettet. Bidderne i første runde af `PARALLEL=4` skriver hver deres cache (de starter samtidig); resten læser.

  **Anbefalede værdier (står i `.env.example`):** `PROMPT_VERSION=v4`, `CONTEXT=on`, `GLOSSARY=on`, `PARALLEL=4`, `READING_SPEED_MAX=25`, `PROMPT_CACHE=true`. Mangler `PROMPT_VERSION`, `CONTEXT`, `GLOSSARY` eller `PARALLEL` helt i `.env`, bruger programmet stadig de gamle værdier (v3, off, off, 1).

- **Trin B3: rettelser efter test16** (18.10.2026).

  1. **Ordlisten fritager kun egennavne**: ordliste-prompten kræver dansk oversættelse af engelske bandeord, skældsord, slang og tiltaleord (bitches → kællinger, dude → mand, holy shit → hold da kæft). `english_word` fritager kun ordlisteudtryk med samme engelske og danske form, der starter med stort bogstav ("The Paragon"). Nye ord: damn, gosh, jeez, seriously, literally, babe, sweetie, honey, bastard, asshole, jerk, loser(s), samt "holy shit", "hell!" og "what the hell" ("shit" alene må stadig stå).
  2. **Ordspil**: prompt v4 siger, at et ordspil, der ikke kan laves på dansk, oversættes ligeud. Nyt rettelsesflag `mixed_case` flager opfundne ord som "sundhedsTHC" (ikke THC, JD's, iPhone, eBay, sundheds-THC eller ord, der starter med stort, som OnlyFans og YouTube).
  3. **Flere faste oversættelser** i prompt v4: frequent-flyer miles → bonuspoint, "Who gives a shit?" → "Hvem fanden går op i det?", "Bye for now" → "Farvel så længe", og "alle sammen" i to ord.
  4. **`inconsistent_term` er mindre følsom**: en bøjning af ordlistens danske form tæller som den samme (de første 4 bogstaver, så regel/reglen/reglerne/regler er ens), og gentagelse i samme replik flages aldrig.

- **Trin B4: hørehæmmede-tekster (HI/SDH) som kilde** (18.10.2026). Talernavnene i HI-tekster hjælper oversættelsen (du/I, han/hun, tiltale), men intet af HI-indholdet må stå i den danske tekst. Den engelske kilde renses derfor (`oversaetter/hi.py`) før bidderne, både i driften og i `oversaet-test`:

  1. **Rensning**: tekst i [klammer] og (parenteser) fjernes, når indholdet kun har STORE bogstaver eller er en kendt lydbeskrivelse (laughs, sighs, whispers, gasps, music, gunshot, indistinct, speaking foreign language osv.). Almindelige parenteser ("We're (almost) there.") røres ikke. Linjer med kun ♪/# eller ♪ ... ♪ (sangtekst) fjernes. Talernavne som `RICK:`, `- CORA:` og `MAN ON RADIO:` (1-3 ord med store bogstaver) fjernes fra teksten, men gemmes; bindestreg og kursiv bevares. En replik uden tekst tilbage droppes. Loggen viser én linje pr. film: `HI-rensning: X lydbeskrivelser, Y musiklinjer, Z talernavne, W replikker droppet` (intet, hvis alt er 0).
  2. **Talernavne som note**: med prompt v4 sendes en linje med kendt taler som `[Rick] Let's go.` (to talere: `- [Rick] Go.` / `- [Cora] No.`). Noten står kun i inputtet; prompt v4 siger, at navnet aldrig må skrives i den danske tekst. Med prompt v3 sendes den rensede tekst uden noter. Nyt rettelsesflag `hi_rest` flager en dansk replik med `[` eller `]` eller en linje, der starter med `NAVN:`.
  3. **Ordlisten** får listen over talere (og teksten med noterne) sammen med rollelisten fra TMDB, så tiltalen (address) bliver bedre.
  4. **`oversaet-test --hi on|off`** (standard on = rens). Rapporten viser HI-rensningens tal og talerne.
  5. Hvilke engelske tekster Bazarr henter, styres i Bazarr (sprogprofilen), ikke her.
  6. **Kildevalg og logning** (opfølgning, 18.10.2026): et indlejret engelsk SDH/HI-spor foretrækkes (titlen har SDH, HI, CC eller HOH som helt ord, eller ffprobe-disposition `hearing_impaired=1`); tekstbaserede spor går stadig forud for billedbaserede. Af flere eksterne engelske filer foretrækkes HI-filen (Bazarrs hi-flag eller `.en.hi.srt`/`.en.sdh.srt`). Loggen viser altid én linje pr. film: `Engelsk kilde: HI (sporets titel/filnavn)` eller `Engelsk kilde: almindelig`. HI = navnet/dispositionen siger det, eller hi.py finder mindst 5 lydbeskrivelser og talernavne i alt. Resultatet gemmes i `items.en_hi` (1/0), fx `SELECT COUNT(*) FROM items WHERE en_hi = 1 AND status = 'faerdig'`. `oversaet-test` viser samme linje i rapporten (stien står nu under `Engelsk fil:`). Efterbehandlingen i Bazarr-tilstand bruger stadig helst den almindelige engelske fil som reference.

- **Trin B4c: rettelser efter test18/test19** (18.10.2026):

  1. **Talerstreger**: har en replik to eller flere linjer med forskellige talernavne (`RICK: ...` / `CORA: ...`), sætter hi.py `- ` foran hver linje uden streg. Samme taler eller ingen taler: intet røres. Når en dansk fil skrives, normaliseres `-Tekst` og `–Tekst` først i en linje til `- Tekst` (alle kilder). Prompt v4 beder om `- ` på alle danske linjer, når den engelske replik har streger, og det nye rettelsesflag `missing_dash` flager en dansk replik, der mangler dem.
  2. **Sangtekst fjernes altid** (`DROP_LYRICS=true`, standard): enhver linje, der starter eller slutter med ♪ eller #, fjernes fra den engelske kilde (alle kilder), og tomme replikker droppes. Tælles som musiklinjer i `HI-rensning`. `DROP_LYRICS=false` giver den gamle regel (kun ♪/#-linjer og ♪ ... ♪).
  3. **Talernavne med tal** (`REPORTER 1:`) fjernes også, og alle kontroller bruger den rensede engelske tekst (også efterbehandlingen i Bazarr-tilstand), så tal fra talernavne og lydbeskrivelser ikke giver `missing_number`.
  4. **`identical_to_english`** flager kun, når den engelske replik har mindst ét almindeligt engelsk ord (ikke "Salam alaikum.", "Merci.", "Allahu Akbar!").
  5. **`english_word`**: checkpoint/checkpoints -> kontrolpost/kontrolposter (også i prompt v4's faste liste).

- **Trin B4d: rettelser efter test20 (The Fix, HI)** (18.10.2026):

  1. **Talerstreger uden streger i kilden**: britiske SDH-tekster markerer talerskift med farver, som forsvinder i .srt. Prompt v4 beder nu om `- ` foran begge danske linjer, når to linjer tydeligt siges af to personer (spørgsmål og svar, ordre og kvittering, to navne i talernoterne) - "er du i tvivl, så lad være". hi.py: har en replik to linjer, hvor kun den ene har et talernavn (`TUCKER: Go.` / `No.`), regnes den anden som en anden taler, og der sættes streger - medmindre navnet står på første linje, og sætningen fortsætter på anden linje. `missing_dash` flager fortsat kun, når den engelske har streger.
  2. **Sangtekst**: har én linje i en replik ♪ eller # i starten eller slutningen, droppes hele replikken (`DROP_LYRICS=true`).
  3. **Ordlisten** indeholder aldrig bandeord, udbrud eller fyldord som termer (shit, fuck, damn, hell, Jesus, okay, yeah, man ...). Det står i ordliste-prompten, og termer på listen `SWEARS_AND_EXCLAMATIONS` i `checks.py` filtreres fra efter svaret (også i gemte ordlister fra tidligere afsnit).
  4. **`missing_number`**: tal med tusindtalsseparator er samme tal (82,000 = 82.000 = 82 000 = 82000).
  5. **Faste oversættelser** (prompt v4 og `english_word`): "Jesus." (udbrud) -> "Jøsses."/"Åh gud.", lifer -> karrieresoldat, "Copy." (radio) -> "Modtaget." (konsekvent), "Flight deck to cockpit" -> "Flydæk til cockpit".
  6. **`oversaet-test --vis-kontekst`**: filmkonteksten og ordlisten øverst i rapporten.

- **Trin B4g: Plex scanner mappen efter upload** (18.10.2026): Bazarrs egen Plex-opdatering kører kun ved download, ikke når vi uploader den danske tekst. Efter en vellykket upload finder programmet det Plex-bibliotek, hvis mappe indeholder filmens/afsnittets mappe (`GET /library/sections`), og beder om en delvis scanning af netop mappen (`GET /library/sections/<id>/refresh?path=<mappe>`, tokenet i `X-Plex-Token`-headeren). Loggen skriver `Plex: bad om scanning af <mappe>` eller en advarsel; oversættelsen påvirkes aldrig (hård tidsgrænse 15 sekunder).
  - `PLEX_URL` (fx `https://plex.stream365.vip`) og tokenet i `/opt/oversaetter/secrets/plex_token.txt` (monteres som `/run/secrets/plex_token`, `PLEX_TOKEN_FILE`). Mangler en af dem, springes trinnet over med én INFO-linje.
  - Stien er den samme som i Radarr/Sonarr (`/mnt/unionfs/...`). Ser Plex mapperne et andet sted, byttes præfikset med `PLEX_PATH_MAP="fra=til"` (standard tom).
  - Resultatet gemmes i `items.plex_refresh` (1 = bedt om, 0 = fejlede, NULL = ikke forsøgt), fx `SELECT title, plex_refresh FROM items WHERE status = 'faerdig'`.

- **Trin B6: Batch-API i driften** (besluttet 19.10.2026 efter test27 på The Fix: Message Batch halverer prisen, 0,86 mod 1,66 USD, med samme kvalitet og 9 minutters ventetid). Plex-reglen (film uden dansk tekst vises først, når teksten er færdig) er udskudt.
  - `.env`: `BATCH_API=true|false` (standard `false`, så en `.env` uden nøglen kører som før; `.env.example` har `true`) og `BATCH_TIMEOUT_MINUTES` (standard 90).
  - **Hvad batch gør**: samme flow som `oversaet-test --batch-api`. Ordlisten og bid 1 oversættes direkte; bid 2 og frem sendes som én Message Batch pr. titel (`custom_id` = bidnummer) med samme instruks, prompt-cache, JSON-skema, effort og max_tokens. En bid, der fejler i batchen, mangler i svarene eller ikke består kontrollen, oversættes bagefter direkte med den sædvanlige logik (genforsøg, halvering, fallback-model). Rettelsesrunden, HI-rensningen, kontrollen, kreditlinjen, uploaden til Bazarr og Plex-scanningen er uændrede.
  - **Ventetid**: scriptet spørger hvert 30. sekund (hård grænse 60 sekunder pr. opslag, ingen genforsøg i SDK'en). Hvert opslag logges på DEBUG, og hvert 2. minut skrives en INFO-linje: `Venter stadig på batch msgbatch_…: 4 min 0 s ventet, status in_progress (i gang 2, lykkedes 0, …)`. Er batchen ikke færdig efter `BATCH_TIMEOUT_MINUTES`, aflyses den; svar, der nåede at blive færdige, bruges, og resten oversættes direkte. Ventetiden tæller ikke med i `TRANSLATE_TIMEOUT_MINUTES`.
  - **Pris**: batchens tokens (ind, ud, cache-læs, cache-skriv) koster 50 % (`BATCH_FACTOR`) og tælles med i `items.cost_usd` og månedsbudgettet. `Færdig`-linjen viser fx `pris: 0.8600 USD (batch 0.5200 USD, direkte 0.3400 USD), batch: 12 bidder, 12 lykkedes, 0 direkte, ventetid 9 min 0 s`.
  - **Genstart**: batchens id gemmes på titlen (`items.batch_id`), så snart batchen er sendt, og slettes, når svarene er hentet. Stoppes containeren midt i ventetiden, sættes titlen ved opstart til `forsoeg_igen` (genstarten tæller ikke som et forsøg), og i første runde hentes svarene fra den gemte batch i stedet for at sende igen (loggen: `… har en gemt batch (msgbatch_…) fra før - svarene hentes derfra`). Ordlisten og bid 1 laves direkte igen (som `--batch-id`). Er batchen ukendt hos Anthropic, udløbet eller aflyst uden et eneste brugbart svar, logges det, feltet nulstilles, og bidderne sendes som en ny batch. Feltet oprettes automatisk i en ældre database ved opstart. Se gemte batcher: `SELECT title, batch_id FROM items WHERE batch_id IS NOT NULL`.
  - **Kendt begrænsning**: titlerne behandles én ad gangen. Mens scriptet venter på en batch, venter de andre titler også, så en sæson på 10 afsnit tager 10 ventetider i træk (ca. 10 × 9 minutter).

- **Oprydning i prisen** (besluttet af Jesper 6.12.2026 efter analyser fra Gemini, ChatGPT og Claude):
  1. **Ordlisten genbruges i serier** (`GLOSSARY_REUSE=true`, standard). Har serien allerede en ordliste, beder programmet kun modellen om det nye i afsnittet (nye navne, øgenavne, steder, udtryk), og seriens termer lægges til bagefter. Har afsnittet ingen nye navne, laves der slet intet ordliste-kald. Loggen skriver `Ordliste: ingen nye navne i afsnittet - genbruger seriens ... uden nyt kald` eller `Ordliste: N nye navne i afsnittet - ...`. `GLOSSARY_REUSE=false` giver den gamle opførsel (hele ordlisten forfra for hvert afsnit).
  2. **De foregående replikker sendes altid med.** Før fik en bid kun de fem foregående replikker, når deres danske tekst var færdig. I en batch (og i parallelle bidder) er den det ikke, så bid 3 og frem blev oversat uden at kende sætningen før. Nu sendes de på engelsk alene, når den danske tekst mangler.
  3. **Kun relevante ordlistepar i hver bid.** `glossary` i forespørgslen indeholder kun tidligere replikker, der har et navn til fælles med biddens replikker eller er præcis samme replik, og hver replik kun én gang. Før var det de 30 seneste, uanset om de havde noget med bidden at gøre.
  4. **Rigtig cachepris.** Cache-læsning koster 5 % af inputprisen for Opus 5.5 og Sonnet 5.5 (før regnet som 10 %). Det ændrer kun regnskabet, ikke regningen.
  5. **Ordliste-kaldet i batch for afsnit** (`GLOSSARY_BATCH=true`, standard; valgt af Jesper 6.12.2026). Regnskabet viste, at ordliste-kaldet koster ca. 0,10 USD pr. titel, og at 63 % er det, der sendes ind. For afsnit sendes kaldet derfor som sin egen Message Batch med ét kald til halv pris, før bid 1 oversættes. Det giver nogle minutters ekstra ventetid pr. afsnit (i en sæson: pr. afsnit). Der ventes højst 30 minutter; så aflyses batchen, og ordlisten kaldes direkte. Ventetiden tæller ikke med i `TRANSLATE_TIMEOUT_MINUTES`. Film får altid ordlisten direkte, så de er hurtigere færdige, og det samme gælder titler uden batch (`BATCH_API=false` eller ønsker med `RUSH_BATCH=false`). Batchens id gemmes ikke: efter en genstart sendes ordlisten igen. Loggen skriver `Ordliste: kaldet sendes som batch til halv pris`. I `oversaet-test --batch-api` sendes ordlisten også som batch, og rapporten viser den på sin egen linje. `GLOSSARY_BATCH=false` giver den gamle opførsel.
  6. **Film og de første ønskede afsnit med det samme** (`FILMS_DIRECT=true` og `RUSH_DIRECT_EPISODES=3`, standard; besluttet af Jesper 8.12.2026). Film oversættes altid direkte uden batch, så de er klar hurtigst muligt (ca. 0,6 USD mere pr. film, ca. 4 USD om måneden ved 6 film). Ved et ønske fra guiden oversættes de første 3 ønskede afsnit pr. serie (i den rækkefølge, guiden sendte dem) direkte, så kunden kan begynde at se; resten af ønsket går i batch. Loggen skriver `<titel>: film oversættes med det samme - oversættes direkte uden batch` eller `<titel>: et af de første 3 ønskede afsnit - oversættes direkte uden batch`. `RUSH_BATCH=false` giver stadig den gamle opførsel (alle ønsker direkte). `FILMS_DIRECT=false` og `RUSH_DIRECT_EPISODES=0` giver opførslen fra 6.12.2026.
  7. **Kombination A: kompakt svar og Haiku-ordliste** (`COMPACT_FORMAT=true`, `GLOSSARY_MODEL=claude-haiku-5-5`, `GLOSSARY_EFFORT=high`, standard; besluttet af Jesper 8.12.2026 efter blindtest runde 8). Opus svarer med én linje pr. replik på formen `nr|tekst` i stedet for JSON. Det giver ca. 26 % færre tokens ud. Ordlisten laves af Haiku 5.5 med high effort i stedet for Opus (ca. 0,002 mod 0,04 USD). Samlet var det 12-27 % billigere på tre testafsnit, og tre AI-dommere fandt kvaliteten på niveau med Opus i dag (stemmer: kombinationen 51, Opus 44, lige 16). Placeringskoder som `{\an8}`, som Opus tabte i ca. 10 % af replikkerne, sættes på igen fra den engelske replik. Et svar med en ukendt kode med `\` giver en omkørsel af bidden. Svarer modellen alligevel med JSON, bruges det. Rettelsesrunden bruger stadig JSON. Loggen skriver `Svarformat kompakt (nr|tekst), ordliste med claude-haiku-5-5 (effort high)`. `COMPACT_FORMAT=false` giver JSON som før, og tomme `GLOSSARY_MODEL=`/`GLOSSARY_EFFORT=` giver ordlisten med oversættelsens model.
  8. **V3b: læsetid og øgenavne** (`READING_BUDGET`, `READING_EXTEND`, `SPLIT_LONG_LINES`, `KEEP_NICKNAMES`, alle `true` som standard; besluttet af Jesper 9.12.2026 efter blindtest runde 9 og tv-test). Replikker, der er for hurtige at læse (over 17 tegn/sek., også efter en forlængelse), får `"max"` med i `lines`, og systeminstruksen beder Opus forkorte dem som en professionel tekster uden at fjerne navne, steder, tal, genstande eller pointen (hellere over loftet). Loftet er aldrig under 60 % af den engelske længde. For hurtige replikker står op til 1 s længere ind i pausen (2 billeder før den næste, højst 7 s, starttiden flyttes aldrig). Linjer over 42 tegn deles i to før kontrollen og igen efter rettelsesrunden (ved tegnsætning, ellers mest lige; dialog med `- ` røres ikke). Ordlisten beholder øgenavne, en person kaldes. På de tre testafsnit: replikker over 17 tegn/sek. faldt fra 29/54/38 % til 11/30/19 %, prisen 0-19 % lavere; tre AI-dommere foretrak V3 i 66 af 90 par mod 19. Loggen skriver `Læsetid: N af M replikker får et loft over antal tegn`, `Linjer over 42 tegn delt i to: N replikker` og `Læsetid: N replikker står længere på skærmen (højst 1 s)`.

- **Testtilstanden kan måle Gemini til den rigtige pris** (bygget 7.12.2026 efter Jespers ønske; driften er uændret og bruger stadig kun Anthropic). `oversaet-test` har fået:
  - `--service-tier flex` (kun `--provider gemini`): Googles Flex-takst på alle kald, halv pris mod svingende svartid (mål 1–15 minutter, hvert kald må vente op til 15 minutter). Rapporten viser `Takst: flex ...; Google svarede: ...`, og prisen regnes med 50 % af listeprisen. Flex er en forhåndsudgave hos Google; svarer Google ikke med taksten, står der "ikke oplyst i svarene".
  - `--native` (kun `--provider gemini`, 18.12.2026): Googles egen API (`models/<model>:generateContent`) i stedet for den OpenAI-kompatible adresse. Kræves for `--effort minimal` på `gemini-helium`. Googles justerbare sikkerhedsfiltre sættes til `BLOCK_NONE`, svaret må fylde op til 32.768 tokens inkl. tænkning, og temperatur sendes ikke til Helium. `--ekstra kompakt` virker nu også med Gemini. Kan ikke kombineres med `--service-tier`. `gemini-helium` koster 1,50/7,50 USD pr. mio. tokens (cache-læsning 5 %).
  - Priser for `gemini-4-hydrogen` (1,50 / 7,50 USD pr. mio.) og `gemini-4-neon` (3 / 15), så rapporten viser en pris i stedet for "pris ukendt". Cachede tokens fra Googles automatiske cache læses (`prompt_tokens_details.cached_tokens`) og regnes til 5 %.
  - `--rettelse`: driftens rettelsesrunde køres på de flagede replikker med samme model og udbyder, filen skrives igen med rettelserne, og rapporten viser rundens pris, hvor mange flag der er tilbage, og de første ti rettelser før og nu.

- **Trin B6b: aldrig HI ved upload, og synk mod lyden** (20.10.2026, efter Clean Hands):
  1. **HI**: den danske tekst uploades altid med `language=da`, `forced=false`, `hi=false` og navnet `<video>.da.srt`, uanset kilde (hentet .srt, indlejret spor, HI/SDH). Der findes kun ét upload-kald (`Bazarr.upload`), og det har bevidst ingen hi-parameter. Registrerer Bazarr alligevel den danske tekst som HI (Bazarrs `hi`-felt eller et `.hi.`/`.sdh.` i stien), skriver loggen `ADVARSEL: Bazarr har registreret den danske tekst til <titel> som HI (...)`.
  2. **Synk efter upload**: Bazarrs automatiske synk kører kun, når Bazarr selv henter en tekst, ikke ved upload. Efter en vellykket upload beder scriptet derfor Bazarr synkronisere den danske tekst mod lyden, samme kald som Sync-knappen: `PATCH /api/subtitles` med `action=sync`, `language=da`, `path=<den danske fil, som Bazarr har registreret den>`, `type=movie|episode`, `id=<radarrId|sonarrEpisodeId>`, `forced=False`, `hi=False`. Nyere Bazarr lægger synken i jobkøen; scriptet venter på jobbet (opslag hvert 10. sekund), højst 10 minutter i alt. Loggen skriver `Bazarr har synkroniseret den danske tekst til <titel> mod lyden (...)` eller en `ADVARSEL: ...`-linje (fejl, fejlet job eller timeout). Først derefter bedes Plex scanne (trin B4g), så Plex ser den synkroniserede fil. Fejler synken, får Plex besked alligevel, og emnet er stadig færdigt. Gælder film og afsnit.
  - `.env`: `SYNC_AFTER_UPLOAD=true|false` (standard `true`). `false` springer synken over med én INFO-linje.
  - Resultatet gemmes i `items.bazarr_sync` (1 = synkroniseret, 0 = fejlede/timeout, NULL = ikke forsøgt), fx `SELECT title, bazarr_sync, plex_refresh FROM items WHERE status = 'faerdig'`.

- **Trin B7: færdige og fejlede oversættelser til appen** (31.10.2026): appens backend viser de seneste oversættelser som RSS (`GET /oversaettelser`), så en widget kan vise dem. Når en titel ender som `Færdig` eller `fejlet` i driften (direct og lingarr), sendes **ét** `POST` til `FEED_URL` med headeren `X-Oversaetter-Token` og JSON:

  | Felt | Indhold |
  |---|---|
  | `title` | filmens titel, eller seriens titel for et afsnit |
  | `media_type` | `movie` eller `episode` |
  | `episode_label` | fx `S5E2` (kun afsnit) |
  | `status` | `done` eller `failed` |
  | `cues` | antal replikker |
  | `minutes` | samlet tid i hele minutter (afrundet; tiden fra `Færdig`-linjen) |
  | `cost_usd`, `cost_dkk` | prisen i dollars og `cost_usd × USD_TO_DKK` med 2 decimaler |
  | `note` | ved fejl den korte årsag fra loggen; ved succes fx `11 flag`, eller HI-advarslen fra trin B6b, hvis den blev logget |

  - `.env`: `FEED_URL` (standard tom = slået fra, med én INFO-linje ved opstart; i drift `https://stream365-backend-production.up.railway.app/oversaettelser`), `FEED_TOKEN_FILE` (standard `/run/secrets/feed_token`, monteres fra `/opt/oversaetter/secrets/feed_token.txt` via `compose.yaml`; samme værdi som `OVERSAETTER_TOKEN` på Railway) og `USD_TO_DKK` (standard 6,7).
  - Kun den endelige status sendes: `forsoeg_igen` (første fejl), `ikke_muligt` (fx billedbaseret tekst) og prøvetilstand sender intet. `oversaet-test` sender aldrig.
  - **Må aldrig skade oversættelsen**: sendingen sker til sidst (efter synk og Plex), hvert forsøg har en hård grænse på 10 sekunder, og ved netværksfejl, timeout eller serverfejl (5xx) prøves der én gang mere. Lykkes det, logges `Feed: sendt <titel>`. Fejler det, logges en WARNING (`Feed: kunne ikke sende <titel> (HTTP 500)`), og titlen er stadig færdig. HTTP 401/403 prøves ikke igen; advarslen siger, at tokenet i `feed_token.txt` skal være det samme som `OVERSAETTER_TOKEN` i backenden. Tokenet logges aldrig.

- **Trin B8: fem rettelser efter driften** (31.10.2026):
  1. **Pause ved udgiftsgrænse og nøglefejl.** Svarer Anthropic "usage limits", "insufficient credit"/"credit balance" eller HTTP 401/403 (ugyldig nøgle) – i ordlisten, en bid, batchen (hele batchen afvist, eller de direkte genforsøg efter batchen) eller rettelsesrunden – så sker dette:
     - titlen afbrydes med det samme. Status sættes tilbage til, hvad den var (typisk `soegt`), og intet forsøg bruges
     - der uploades intet, og ingen replik "beholder den engelske tekst"
     - loggen får én ERROR med årsagen, fx `Anthropic melder, at udgiftsgrænsen er nået (usage limits) - Film er afbrudt uden upload, og status er uændret (soegt). Pause i 30 minutter, prøver igen kl. 17:30`
     - i pausen (`ACCOUNT_PAUSE_MINUTES`, standard 30) gør runderne intet andet end at skrive én linje: `Pause pga. udgiftsgrænse, prøver igen kl. 17:30` (eller `Pause pga. nøglefejl ...`)
     - efter pausen prøves igen. Virker det stadig ikke, holdes en ny pause.

     En betalt batch beholder sit id (`items.batch_id`), så svarene hentes efter pausen i stedet for at blive sendt igen. Netværksfejl, 5xx/overbelastning og timeout håndteres som før (genforsøg, halvering, `forsoeg_igen`).
  2. **95 %-reglen.** En titel uploades kun, hvis mindst 95 % af replikkerne faktisk er oversat. Ellers logges en ERROR (`kun 8 af 10 replikker (80 %) blev oversat - under 95 %, intet uploadet`), og titlen fejler som en almindelig fejl (`forsoeg_igen`, derefter `fejlet`). "Beholder den engelske tekst" er kun i orden for enkelte replikker.
  3. **Mærket læses hver runde.** Mærkelisten fra Radarr/Sonarr hentes forfra i hver runde (det gjorde den allerede – nu er det dækket af en test), så et nyt mærke virker uden genstart.
  4. **Runde-linjen går op.** `Runde:` slutter nu med `N fejl ved opslag, M ukendt i Bazarr`. Fejl ved opslag tæller opslag i Radarr/Sonarr, der fejlede, plus Bazarr-kald, der fejlede under søgningen (start eller opslag bagefter).
  5. **`glem`** sletter uden flag kun `fejlet`, `sprunget_over` og `ikke_muligt`; alle andre statusser (også `faerdig`) kræver `--alle` (se "Kør en film forfra: glem").
  6. **HI-mærke efter upload.** Bazarr gemmer af og til vores danske tekst som `.da.hi.srt` (set på Gold Rush 15x2), selv om uploaden er `hi=false`. Efter synken (trin B6b) og før Plex tjekkes det:
     - registrerer Bazarr teksten som HI, gemmes først en kopi af filen i `/opt/oversaetter/data/hi-fund/` (`/data/hi-fund/` i containeren, højst 10 filer, navngivet `<nøgle>-<filnavn>`), så vi kan finde mønstret senere
     - filen omdøbes fra `.da.hi.srt` til `.da.srt` (kun hvis `.da.srt` ikke findes)
     - Bazarr bedes scanne filmen/serien igen (samme kald som "Scan Disk"), og der tjekkes igen (højst 1 minut)
     - loggen viser `HI-mærke: omdøbt ...` og `HI-mærke rettet: ...`, eller `ADVARSEL: Bazarr ser stadig ikke ... som almindelig`
     - feedet (trin B7) får stadig noten om HI.
  7. **Scan disk før "ingen engelsk tekstkilde".** Finder programmet ingen engelsk kilde i Bazarrs liste, beder det først Bazarr om "Scan Disk" for filmen/serien (samme kald som knappen) og læser listen igen, før det giver op og søger efter engelsk. Det sker én gang pr. titel (tidspunktet gemmes i `items.disk_scan_at`; `glem` nulstiller det). Årsag: Bazarr havde ikke indekseret Gold Rush sæson 17, selv om filerne havde et indlejret engelsk SDH-spor. Loggen viser `Ingen engelsk tekstkilde til X i Bazarr - beder Bazarr scanne disken og tjekker igen` og derefter `Efter scan disk har Bazarr en engelsk kilde til X: ...` eller `Heller ingen engelsk tekstkilde til X efter scan disk`. I prøvetilstand scannes der ikke.

- **Trin B9: dansk lyd og venteregel med danske streamingtjenester** (besluttet af Jesper 31.10.2026): titler, der ligger på en dansk streamingtjeneste, skal have chancen for at få en officiel dansk tekst, før vi oversætter. Titler uden udsigt til dansk oversættes med det samme.
  1. **Dansk lyd oversættes aldrig.** Før søgning og venteregel tjekkes, om titlen har dansk lyd: originalsproget fra Radarr/Sonarr (gratis og lokalt; kun hvis feltet mangler, spørges TMDB, `original_language == "da"`), og ellers et dansk lydspor i filen (ffprobe, samme værktøj som ved indlejrede tekster – fx en dansk dub). Så får titlen status `ikke_muligt` med loglinjen `Springer over: X - dansk lyd, ingen tekst nødvendig (originalsprog dansk ifølge Radarr)` eller `(dansk lydspor i filen)`. Der søges ikke i Bazarr, tjenesterne slås ikke op, og intet sendes til feedet. Gælder også mærkede titler og Seerr-ønsker. Lydsporene undersøges én gang pr. fil (en ulæselig fil prøves igen efter et døgn). Som ekstra sikkerhed bør Bazarr-profilen "Dansk" have **Exclude If Matching Audio** slået til, så Bazarr slet ikke melder titler med dansk lyd som manglende.
  2. **Opslag af tjenester**: TMDB `movie/{id}/watch/providers` og `tv/{id}/watch/providers`, landet DK, typerne `flatrate` (abonnement), `free` og `ads` – ikke `rent`/`buy`. Nøglen er den eksisterende `tmdb_api_key.txt`. Serier slås op på serieniveau (tmdbId fra Sonarr, ellers via tvdbId og TMDB find), og alle afsnit deler svaret. Svaret gemmes i databasen (`items.dk_providers`, `items.providers_checked_at` og tabellen `lookups`) og slås op igen højst én gang i døgnet. Felterne oprettes automatisk ved opstart.
  3. **Reglen**, når en gyldig søgning ikke fandt dansk, og der er en engelsk tekst:
     - ingen dansk tjeneste: oversæt som før
     - mindst én dansk tjeneste: status `venter_paa_dansk`, og der oversættes ikke endnu. Én gang i døgnet bedes Bazarr søge dansk igen (samme kald som altid). Findes dansk, er titlen færdig uden oversættelse, med tjenesten i loggen (`... ventede på dansk; ligger på Netflix`). Finder Bazarr selv dansk imens, ses det også.
     - efter ventetiden uden dansk: oversæt alligevel, med loglinjen `Ventetiden udløb: X har ventet 7 dage på dansk (ligger på Viaplay) - oversætter alligevel`
     - ventetid: `PROVIDER_WAIT_DAYS_MOVIES` (standard 7) for film og `PROVIDER_WAIT_DAYS_SERIES` (standard 3) for afsnit, regnet fra første gang titlen kom til at vente
  4. **Fejl**: fejler TMDB-opslaget (netværk, titlen ikke fundet, intet TMDB-id), regnes titlen for at være uden dansk tjeneste og oversættes straks. Det logges én gang pr. titel (`Kunne ikke slå danske streamingtjenester op for X hos TMDB ...`). Uden TMDB-nøgle står det én gang i loggen ved opstart, og ingen titler venter.
  5. **Log**: `Venter på dansk: X ligger på Netflix (højst 7 dage)` skrives kun første gang, og derefter kun ved ændring (dansk fundet, ventetid udløbet, ikke længere på en dansk tjeneste). `Runde:` har tallet `N venter på dansk`. En titel, der fik en officiel tekst, sendes ikke til feedet (det er ikke en oversættelse).
  6. **Hvad TMDB kan og ikke kan**: TMDB (via JustWatch) viser kun, hvad der ligger på tjenesterne **nu** – ikke hvad der kommer. En film, der først kommer på Netflix om en måned, oversættes altså straks. TMDB siger heller ikke, om tjenesten har en dansk tekst; det er netop det, ventetiden giver Bazarr tid til at finde.
  - `.env`: `PROVIDER_WAIT=true|false` (standard `true`; `false` = ingen ventetid som før B9), `PROVIDER_WAIT_DAYS_MOVIES` og `PROVIDER_WAIT_DAYS_SERIES`. Reglen om dansk lyd gælder altid.
  - Se ventende titler: `SELECT title, dk_providers, wait_started_at FROM items WHERE status = 'venter_paa_dansk'`.

- **Trin B11: serverstatus til appen** (31.10.2026): hvert 5. minut sendes **ét** `POST` til `STATUS_URL` (i drift `https://stream365-backend-production.up.railway.app/status/feeder`) med headeren `X-Oversaetter-Token` (samme token som feedet, `FEED_TOKEN_FILE`) og JSON med serverens tilstand. Jobbet kører i sin egen tråd ved siden af driften og **må aldrig påvirke oversættelsen**: det læser kun, databasen åbnes skrivebeskyttet på sin egen forbindelse, alle fejl fanges, hvert kald har en grænse på 10 sekunder, alle målinger kører samtidig med en fælles frist på 45 sekunder, og hele jobbet tager højst 60 sekunder. Hænger en måling (fx et hængende mount), udelades feltet, og der startes ikke en ny måling, før den gamle er færdig.
  - **Felter** (alle valgfri – et felt, der ikke kan læses, udelades, og årsagen logges én gang: `Status: seerr_pending udelades - Seerr svarede med HTTP 401 ...`; virker det igen: `Status: seerr_pending virker igen`):

  | Felt | Kilde |
  |---|---|
  | `disk_free_gb` | ledig plads på `STATUS_DISK_PATH` (standard `/`, containerens rod = serverens Docker-disk) |
  | `unionfs_free_gb` | ledig plads på `STATUS_UNIONFS_PATH` (standard `/mnt/unionfs`) |
  | `mount_ok` | `STATUS_MOUNT_FILE` (eller mappen `/mnt/unionfs/Media`) kan læses inden for 5 sekunder |
  | `containers_down` | navne fra `STATUS_CONTAINERS`, der ikke kører (kun via en docker-socket-proxy, se nedenfor) |
  | `cpu_pct`, `ram_pct`, `load`, `uptime_days` | `/proc/stat`, `/proc/meminfo`, `/proc/loadavg`, `/proc/uptime`. Uden lxcfs viser de serverens egne tal, også inde i containeren. CPU er gennemsnittet siden forrige besked (første gang over 1 sekund) |
  | `radarr_queue`, `sonarr_queue` | `GET /api/v3/queue` → `totalRecords` |
  | `failed_downloads` | køposter (Radarr + Sonarr, de første 500 af hver) med `status` warning/failed eller `trackedDownloadStatus` warning/error |
  | `download_speed_mbps` | qBittorrent `GET /api/v2/transfer/info` (`dl_info_speed` × 8 / 1.000.000) |
  | `seerr_pending` | Seerr-ønsker med status pending |
  | `bazarr_wanted_movies`, `bazarr_wanted_episodes` | Bazarrs wanted-lister (`total`) |
  | `bazarr_no_english` | titler, scriptet har noteret uden engelsk kilde (`status = 'mangler_engelsk'`) |
  | `plex_streams`, `plex_transcodes`, `plex_bandwidth_mbps` | Plex `GET /status/sessions` (afspilninger, video-transcodes, samlet båndbredde). Bruger `PLEX_URL` og `plex_token.txt` fra trin B4g. Erstatter en Tautulli/Tracearr-widget. Standard `STATUS_PLEX=false` (udelades), indtil backenden kender felterne |
  | `translator` | `state` (`i_gang`, `venter` = venter på en Message Batch, `pause` = trin B8-pause, `ledig`), `title`, `batch_wait_min`, `queue` (titler valgt til oversættelse i runden, der ikke er behandlet endnu), `waiting_for_danish`, `failed` (status `fejlet`, ændret i denne måned), `month_usd` (scriptets eget forbrug, som budgettet), `budget_usd`, `pause_until` |

  - **Docker** (`containers_down`): Docker-socket'en monteres **ikke** i oversætteren (`:ro` begrænser ikke Docker-API'et – den, der kan bruge socket'en, kan styre alle containere). Feltet virker kun via en docker-socket-proxy på Docker-netværket, fx `tecnativa/docker-socket-proxy` med kun `CONTAINERS=1` (alt andet slået fra), og `STATUS_DOCKER=http://dockerproxy:2375` i `.env`. Jobbet laver kun `GET /containers/json`. Standard er `STATUS_DOCKER` tom: så udelades feltet med én INFO-linje (`Status: containers_down udelades - STATUS_DOCKER er tom ...`). En værdi, der ikke er en http-adresse (fx en socket-sti), afvises på samme måde.
  - **qBittorrent**: `QBITTORRENT_URL` (Web UI-adressen på Docker-netværket, fx `http://qbittorrent:8080`) og `bruger:kode` i `/opt/oversaetter/secrets/qbittorrent.txt` (kun det første `:` deler). Mangler en af dem, udelades `download_speed_mbps` med én INFO-linje. Login og kode logges aldrig.
  - **Backenden**: ingen genforsøg (næste besked kommer om 5 minutter). Svarer backenden med fejl (fx HTTP 500) eller ikke inden for 10 sekunder, logges én WARNING (`Status: POST udelades - backenden svarede med HTTP 500`) – og først igen, hvis årsagen ændrer sig. Virker det igen: `Status: sendt igen til ...`. Driften er upåvirket.
  - `.env`: `STATUS_URL` (standard tom = slået fra, én INFO-linje ved opstart), `STATUS_CONTAINERS`, `STATUS_DOCKER` (standard tom), `STATUS_DISK_PATH`, `STATUS_UNIONFS_PATH`, `STATUS_MOUNT_FILE`, `STATUS_PLEX` (standard `false`), `QBITTORRENT_URL` og `QBITTORRENT_FILE` (se `.env.example`).

- **Trin C1: alt nyt oversættes** (besluttet af Jesper 8.11.2026, del af planen "intet på Plex uden danske tekster"):
  1. **Hvad er nyt**: film og afsnit, der står som importeret (`downloadFolderImported`) i Radarr/Sonarr-historikken efter `TRANSLATE_ALL_SINCE` (højst `NEW_LOOKBACK_DAYS`, standard 14, dage tilbage). De er med i udvælgelsen med grunden `nyt` uden Seerr-ønske eller mærket `oversaet`. Det gamle bibliotek følger de gamle regler (Seerr og mærket), så der ikke kommer en regning for tusindvis af gamle afsnit. Tom `TRANSLATE_ALL_SINCE` = slået fra.
  2. **Sprogprofil**: Bazarr kan kun søge og modtage en upload for en titel med en sprogprofil (uden profil fejler begge kald inde i Bazarr). Nye serier/film uden profil får derfor `BAZARR_PROFILE` (standard `Dansk`) med samme kald som profilvalget i Bazarr (`POST /api/series` / `/api/movies`). Loggen skriver `Nyt: <titel> fik sprogprofilen Dansk i Bazarr`.
  3. **Sikring**: en serie med profil får alle sine gamle afsnit på Bazarrs wanted-liste. Profilen sættes derfor kun, når Bazarrs egen søgning efter manglende tekster står på **Manually** for både serier og film (`wanted_search_frequency` = 876000, læst fra `/api/system/settings` – kun de to tal læses, intet logges). Ellers skrives én advarsel (`Nyt: Bazarr søger selv efter manglende tekster ...`), og der sættes ingen profiler. Titler, der allerede har en profil, oversættes stadig. De gamle afsnit på wanted-listen bliver "ikke valgt" som før.
  4. **Ny fil**: kommer der en ny import (fx en opgradering) efter sidste behandling af en titel (færdig, fejlet, ikke muligt, sprunget over), behandles den forfra: `Ny fil til episode:5 efter sidste behandling (status faerdig) - behandles igen`.
  5. Fejl i historikken eller i Bazarr stopper aldrig runden; så behandles kun Seerr og mærket den runde.
- **Trin C2: intern adresse til Fangarr** (8.11.2026): en lille webserver i sin egen tråd på `API_PORT` (0 = slået fra). Den nås kun fra Docker-netværket `saltbox` (`http://oversaetter:8090`) – ingen Traefik, ingen DNS, ingen åben port på serveren. Alle kald undtagen `/api/health` kræver headeren `X-Api-Token` = `API_TOKEN`. Kun læsning: databasen åbnes skrivebeskyttet for hvert kald, så webserveren aldrig skriver i den eller blokerer oversættelsen. `GET /api/status` (tilstand, titel, kø, pause, forbrug, loft, seneste runde, advarsel fra C1), `GET /api/items?status=faerdig,fejlet&limit=100&days=30` (titler uden fuld sti – kun filnavnet), `GET /api/spend?days=30` (pr. dag og type; test uden titel tæller ikke), `GET /api/config` (indstillinger uden nøgler). Knapper (POST) kommer i en senere fase.
- **Trin C3: skjult indtil dansk** (8.11.2026, `REVEAL=true`): Autoscans import-hændelser slås fra i Sonarr/Radarr, så nye filer ikke kommer i Plex af sig selv. En tråd (`oversaetter/udgiv.py`) læser hvert `REVEAL_INTERVAL_SECONDS` (90) nye importer fra historikken (siden trinnet blev slået til, højst `REVEAL_LOOKBACK_HOURS` tilbage) og gemmer dem i tabellen `reveal` som `venter`. En fil er klar ved dansk originalsprog (Radarr/Sonarr), dansk lydspor eller indlejret dansk tekst (ffprobe, læses én gang pr. fil) eller en dansk tekstfil ved siden af videoen. Plex bedes scanne mappen (samme kald som B4g), når alle ventende filer i mappen er klar – Plex scanner en hel mappe ad gangen. Sikkerhedsnet: efter `REVEAL_SAFETY_HOURS` (24) vises filen (og resten af mappen) alligevel med `shown_by=sikkerhedsnet`; Fangarr sender Telegram om hver. En fil, der er væk, mens mappen findes, bliver `erstattet` (den nye fil er en ny import); mangler hele mappen, ventes der. Efter en oversættelse vækkes tråden; ældre titler og filer, der allerede er vist, får Plex-scanningen direkte som før. `GET /api/reveal?days=7` viser de skjulte (med alder, tidspunkt for sikkerhedsnet og oversættelsens status) og de senest viste – kun filnavne. Viste/erstattede rækker slettes efter 30 dage.
- **Trin C4: knapperne i Fangarr** (8.11.2026): de eneste kald på den interne adresse, der ændrer noget – og kun i Oversætterens egen database (samme `X-Api-Token`). `GET /api/estimate?series_id=…|movie_id=…` giver afsnit pr. sæson fordelt på dansk (tekst/tale i Bazarr eller færdig) / i gang / mangler og en pris ud fra gennemsnittet de seneste 30 dage (fast 0,54/0,83 USD indtil der er 3 titler). `POST /api/translate` ("Oversæt nu") lægger de valgte sæsoner/filmen i tabellen `manual`; hovedløkken behandler dem som nye (sprogprofil i Bazarr – kun når Bazarrs egen søgning står på Manually – gyldig søgning efter dansk, så oversættelse), også uden `TRANSLATE_ALL_SINCE`. `POST /api/items/retry` ("Prøv igen") glemmer titlen og lægger den i `manual`. `POST /api/items/skip` ("Opgiv") giver status `opgivet`, som aldrig vælges igen (medmindre der kommer en ny fil). Færdige og igangværende titler kan ikke røres herfra (409). Valg i `manual` ryddes efter 30 dage. Efter et tryk vækkes løkken, så runden starter med det samme.
- **Trin C5: kom filen faktisk i Plex?** (15.11.2026, `REVEAL_VERIFY=true` som standard): Plex blev før kun bedt om at scanne én gang. Plex' server henter medierne over nettet og opdager nye mapper med lidt forsinkelse, så en scanning få sekunder efter importen kunne finde ingenting – fem NORDiC-film (9.–14. nov.) kom derfor aldrig i Plex, selvom de stod som vist. Nu får en vist fil `plex_state=tjekkes`, og `udgiv.verify()` slår den op i Plex 2 minutter efter scanningen. Plex kan ikke søge på en sti, så `plex.Library` henter filerne bag de 300 senest tilføjede titler i biblioteket og – kun hvis filen ikke er dér (fx en opgradering af en gammel titel) – hele biblioteket i sider af 1000. Er filen der, bliver den `ok`. Mangler den, bedes Plex scanne mappen igen (én gang pr. mappe pr. omgang), og der tjekkes igen efter 5, 15 og 60 minutter; derefter står den som `mangler`, og der prøves hver time, indtil der er gået 24 timer (`opgivet`). Svarer Plex ikke, tælles det ikke som mangler – kontrollen prøves igen efter 5 minutter uden ny scanning. En fil, der er skiftet ud, bliver `væk` (den nye fil har sin egen række). `GET /api/reveal` har fået `plex` og `plex_tries` på hver vist række samt listerne `plex_missing` (mangler/opgivet) og `plex_fixed` (fundet efter at have manglet); Fangarr sender Telegram ud fra dem.

## Hvis noget går galt

- Mislykkes en oversættelse, prøves den igen ved næste runde. Går det galt igen, markeres den som "fejlet" og prøves ikke igen automatisk.
- `Pause pga. udgiftsgrænse, prøver igen kl. ...` – Anthropic-kontoen har nået sin udgiftsgrænse eller mangler credits. Hæv grænsen eller køb credits i Anthropic Console. Programmet prøver selv igen efter pausen, og ingen titler har mistet et forsøg (se "Trin B8"). `Pause pga. nøglefejl` betyder, at nøglen i `/opt/lingarr/secrets/anthropic_api_key.txt` er forkert.
- Titler, der fejlede pga. udgiftsgrænsen før trin B8 (status `fejlet`), kan sættes i gang igen med `glem`.
- Billedbaserede undertekster (PGS/VobSub) kan ikke oversættes og springes over. Mangler ffmpeg, eller fejler udtrækningen, prøves emnet igen i næste runde.
- Når en replik ender med at beholde den engelske tekst (afvist af begge modeller eller ugyldigt svar), står det som `ERROR ... beholder den engelske tekst` og `ADVARSEL: N af M replikker ... beholder den engelske tekst` i loggen.
- Fejler uploaden til Bazarr, står der `ADVARSEL: Upload til Bazarr fejlede` i loggen; filen er så skrevet ved siden af videoen, og Bazarr er bedt om at scanne disken.
- Fejler synken efter upload (eller tager over 10 minutter), står der `ADVARSEL: Bazarr ... ikke synkroniseret` i loggen. Teksten er uploadet, Plex har fået besked, og synken kan tages med Sync-knappen i Bazarr (se "Trin B6b").
- Bliver en oversættelse ikke færdig inden for `TRANSLATE_TIMEOUT_MINUTES`, gemmes intet, og emnet prøves igen i næste runde (direct).
- Alle kald til Anthropic, Bazarr, Radarr, Sonarr og Seerr har en fast tidsgrænse, så intet kan vente for evigt.
- (lingarr) Afviser korrekturmodellen en bid (refusal), prøves den én gang mere delt i to halvdele. Afvises en halvdel igen, eller giver en bid et ugyldigt svar eller timeout, springes den over (Haikus tekst beholdes), og der fortsættes med næste bid.
- (lingarr) Efterbehandlingen af ét emne må højst tage `POSTPROCESS_TIMEOUT_MINUTES` (standard 30) minutter. Derefter gemmes filen med de rettelser, der er nået, og loggen skriver en advarsel. Kreditlinjen sættes altid ind, og filen gemmes altid.
- Rammer hovedløkken en uventet fejl, logges hele fejlen, emnet markeres som "forsoeg_igen", og løkken fortsætter med næste runde.
- Ved opstart genoptages emner, der stod som "i_gang" (fx efter genstart), og loggen skriver hvilke.
- `Feed: kunne ikke sende ...` – appen har ikke fået linjen til RSS-widgeten (se "Trin B7"). Oversættelsen er ikke påvirket. Ved `HTTP 401` er tokenet i `/opt/oversaetter/secrets/feed_token.txt` forkert eller tomt.
- `Status: ... udelades - ...` – ét felt i serverstatus kunne ikke læses (se "Trin B11"). Oversættelsen er ikke påvirket. `Status: POST udelades - backenden svarede med HTTP 401` betyder, at tokenet i `feed_token.txt` ikke er det samme som `OVERSAETTER_TOKEN` i backenden.
- (BATCH_API) Stoppede programmet, mens det ventede på en batch, hentes svarene fra den gemte batch i første runde efter opstart - der sendes ikke en ny (se "Trin B6").

## For udviklere

```bash
pip install -r requirements.txt pytest ruff
ruff check . && ruff format --check . && pytest
```

GitHub-handlingen "Tjek" kører det samme plus `docker build` ved hvert push.

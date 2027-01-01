# EMHASS en de kwartierplanning

De planner maakt voor één AC-gekoppelde accu een schema vanaf het huidige kwartier tot uiterlijk het einde van morgen. Home Assistant vraagt iedere vijf minuten een berekening aan en bereidt dertig seconden vóór iedere kwartierwissel de vooruitblik opnieuw voor. Ook bij gewijzigde prijzen of vermogensgrenzen en de overgang van een handmatige stand naar **Automatisch** rekent EMHASS opnieuw. De fysieke nul-op-de-meterregeling heeft haar eigen snellere meetcyclus.

Iedere berekening begint met de gemeten acculading en de resterende tijd in het lopende kwartier. Een start om 18:10 rekent voor de eerste stap dus met vijf minuten, gevolgd door volledige kwartieren. De eerste invoer wordt voor het vaste EMHASS-tijdrooster naar een gelijkwaardige gemiddelde energiestroom omgerekend; het openbare plan blijft werkelijk vermogen in watt tonen. De eerste rij vermeldt de meegenomen duur in `modeled_seconds`. De aanvraag legt het model voor één AC-gekoppelde accu met lineaire energiekosten expliciet vast, zodat afwijkende opgeslagen EMHASS-instellingen deze omrekening niet veranderen. De opgeslagen serverconfiguratie blijft intact.

Tijdens een berekening blijft het bestaande geldige plan actief. De nieuwe uitkomst verschijnt pas als de volledige berekening gecontroleerd is. Op de kwartiergrens mag de nog geldige planning uit het vorige kwartier maximaal zestig seconden overbruggen, ook als de voorbereiding vlak voor de grens mislukt. Tijdens die overdracht blijft de actie uit de zojuist lopende rij gelden: laden blijft laden, ontladen blijft ontladen en rust blijft rust. De vooruitberekende volgende rij wordt pas toegepast zodra een volledige berekening uit het nieuwe kwartier gereed is. Voor deze overbrugging moeten zowel de lopende als volgende rij uniek en geldig zijn. Sessie, prijsversie, gekozen strategie en instellingen moeten nog overeenkomen, en alle actuele elektrische en SOC-controles gelden bij iedere schrijfactie. Een mislukte berekening laat het gecontroleerde actieve plan staan zolang zijn oorspronkelijke geldigheid en bijbehorende instellingen nog kloppen. De planner bewaart dit plan in `planner/plan_actief.sqlite3`; een procesvergrendeling en atomische overdracht voorkomen dat een oudere uitkomst een nieuwere vervangt. Deze bewaring verlengt de vervaltijd niet. Een nieuw geldig plan dat bewust rust kiest, neemt direct over.

De driver geeft iedere expliciete opdracht een korte looptijd van maximaal 25 seconden, met 3 seconden transportmarge. De klokwisseling naar een nieuw kwartier maakt die opdracht niet meer ongeldig. Laden blijft laden, ontladen blijft de actuele huisvraag volgen en rust blijft 0 W tijdens het rekenen. Er is geen tussentijdse verplichte rust of fabrieksmodus. Een nieuwe gecontroleerde planrij mag de richting op het bedoelde tijdstip veranderen. Zonder nieuwe expliciete opdrachten, bij een fout, handmatig uit of na een herstart blijft de bestaande vrijgavebeveiliging gelden. De fysieke grenzen en Modbus-wachttijden zijn niet verhoogd.

De snelle vermogensregeling draait los van EMHASS. Een bevestigde opdracht geeft aan welk vermogen de omvormer heeft geaccepteerd. Het gemeten AC-vermogen laat zien wat de accu op dat moment werkelijk levert. Dat kan nog enkele seconden achterlopen. Ook de P1-meter heeft een eigen meetritme. Als een meting nog de oude situatie laat zien, kan te vroeg bijsturen dezelfde verandering twee keer meetellen.

Bij het opstarten geeft Home Assistant de planner een nieuwe sessie. Zodra er verse SOC-gegevens en bruikbare prijzen zijn, kan de eerste berekening slagen. De fysieke hoofdschakelaar begint uit. Inschakelen en bevestiging van de fysieke vrijgave vragen opnieuw een berekening aan. Ontbreekt een actueel plan, dan probeert Home Assistant het elke 30 seconden opnieuw zolang er ruimte is voor een berekening. Als een oud plan nog op het dashboard staat, kan alleen een geldig plan uit de huidige sessie en het huidige kwartier een automatische opdracht vrijgeven.

## Schaduwproef bij terugkeer naar Automatisch

In pakket 0.6.24 vergelijkt de planner twee uitkomsten. De eerste is het laatste gecontroleerde plan dat tijdens **Laden**, **Ontladen**, **Rust**, **Verkopen** of **NOM** is berekend. De tweede is de nieuwe berekening bij terugkeer naar **Automatisch**. De bestaande regeling bepaalt alle echte opdrachten. De proef start geen berekening, slaat geen aanvraag over en geeft de omvormer geen opdracht.

De proef gebruikt de echte standwissel en zoekt in de eerste vijf seconden naar een bruikbare meting van de P1-meter en de omvormer. Het plan moet bij hetzelfde kwartier, dezelfde sessie, prijzen, instellingen en hetzelfde installatieprofiel horen. De actuele acculading mag hooguit 0,4 procentpunt afwijken van de verwachte lading op het meetmoment. Het verschil tussen de gemeten en de verwachte netto huisvraag moet kleiner zijn dan 500 W. De proef kijkt ook naar de vermogensgrenzen, laadpaalvoorrang, waarschuwingen en de vorige opdracht. Er wordt geen toestemming voor verkoop overgenomen.

### De metingen bekijken

Open **Ontwikkelaarstools → Statussen** en zoek naar `sensor.vp_regelstatus` of `sensor.vp_plan`. Open het attribuut `plan_shadow`. Kijk bij een recente terugkeer ook naar de tijd van die gebeurtenis. Een teller zegt op zichzelf niets over de laatste opdracht.

| Gegeven | Betekenis |
| --- | --- |
| `last_return.reason` | Waarom het eerdere plan in de vergelijking wel of geen kandidaat was. Bij ontbrekende gegevens blijft het resultaat onbevestigd. |
| `waiting_for_meters` | De nieuwe berekening was al klaar voordat er verse metingen van zowel P1 als de omvormer waren. De proef telt dit bij onvolledig bewijs. |
| `last_return.observed_w` | Eerst het geplande vermogen tijdens de handmatige opdracht en daarna het nieuwe plan, beide in watt voor hetzelfde kwartier. Deze vergelijking kan ook bij ontbrekende metingen zichtbaar zijn en geeft geen toestemming om het oude plan te gebruiken. |
| `last_return.direction` en `fresh_direction` | De voorgestelde richting en de richting van het nieuw berekende plan. Controleer ook `same_watts`. Dezelfde richting kan een ander vermogen betekenen. |
| `last_return.time_to_plan_ms` | Tijd tussen terugkeer en de nieuwe uitkomst bij de planner, in milliseconden. De fysieke omvormer kan later reageren. |
| `last_return.lead_ms` | Tijd van de vergelijkbare meting tot het nieuwe plan. Dit is hooguit potentiële tijdwinst, ook als beide plannen overeenkomen. |
| `totals.returns`, `eligible`, `blocked`, `incomplete` en `blocks` | Aantal waargenomen overgangen, mogelijke hervattingen, blokkades, onvolledig bewijs en redenen. |
| `totals.different_direction` | Aantal vergelijkingen waarbij het nieuwe plan een andere richting koos. |
| `totals.background` | Hoe vaak de echte herberekening in de simulatie naast een hervatting had kunnen lopen. |
| `totals.would_coalesce` en `unknown_queue` | Mogelijke dubbele aanvragen en aanvragen met onvoldoende gegevens voor een vergelijking. |
| `totals.emhass_requests`, `http_429` en `recovered_429` | Werkelijke rekenpogingen, door EMHASS geweigerde pogingen en berekeningen die na een weigering alsnog zijn geaccepteerd. |

Alleen een periodieke controle of inhaalpoging binnen vijf seconden na de oorspronkelijke start kan als dubbel meetellen. De invoer, instellingen en voorspellingen moeten gelijk zijn. In de laatste dertig seconden van een kwartier, bij een wijziging of na een weigering telt de proef geen besparing. Ook binnen vijf seconden loopt de resterende kwartierduur terug. Vergelijkbare invoer garandeert daarom geen identieke uitkomst. Een dubbele aanvraag is geen aangetoonde oorzaak van HTTP 429.

De proef houdt lokaal één record bij in `planner/plan_schaduw.sqlite3` met het laatst bruikbare handmatige plan, de vergelijkingsgegevens en tellers. Het actieve plan blijft in `planner/plan_actief.sqlite3`. Na een nieuwe startsessie vervalt het oude vergelijkingsplan. De tellers lopen door. Bij een onleesbaar proefbestand toont `status` de waarde `observation_unavailable` en blijft de gewone planning bruikbaar.

## Automatisch laden bij een plotselinge stijging van het huisverbruik

Een grootverbruiker kan inschakelen terwijl de accu volgens plan laadt. De netafname stijgt dan en er blijft minder ruimte over om de accu te laden. Vanaf 0.6.12 kan een duidelijke stijging al vóór de volgende vaste controle een nieuwe beoordeling starten. De driver toetst een laadopdracht bij de eerste beoordeling en opnieuw vlak voor het schrijven naar de omvormer.

Bij weinig netruimte houdt de regeling voor gepland laden een marge aan van maximaal 300 W en hoogstens een kwart van de resterende ruimte. Is er bijvoorbeeld nog 800 W ruimte, dan is de marge hoogstens 200 W. De accu kan daardoor iets langzamer laden. Dit verkleint de kans dat een kleine volgende stijging van de huisvraag de opdracht alsnog te groot maakt.

Na een bevestigde 0 W kan gepland laden eerder hervatten bij minstens drie onafhankelijke, stabiele meetparen over minimaal 3,2 seconden. Voor elk paar moeten zowel de P1-meter als de omvormer een nieuwe meting leveren. Dezelfde waarden opnieuw uitlezen zonder nieuw meetrapport telt niet mee. Het gemeten AC-vermogen moet binnen 45 W van nul liggen. De regeling controleert ook of de netafname en de beschikbare ruimte stabiel blijven. Het attribuut `charge_window` van **VP P1 status** laat tijdens deze controle zien hoeveel meetparen al meetellen. Er moet nog steeds een geldig laadplan zijn en alle beveiligingen blijven gelden. Bij ongeldige metingen of een communicatiepauze kan de regeling de herstelcontroles niet overslaan.

## Sneller reageren op korte verbruikspieken

Vanaf **0.6.4** werkt dit vanzelf als je **Automatisch** en **Vooruit plannen** gebruikt met een geldige planning en actieve sturing. Er zijn geen nieuwe instellingen nodig.

Stel dat je koffieapparaat twee keer kort opwarmt. Tijdens de eerste piek verhoogt de accu het vermogen. Zodra het verwarmingselement uitschakelt, kan de netmeter kort teruglevering tonen. De regeling kan nu eerder terugschakelen en bij de tweede piek eerder weer opschakelen.

| Situatie | Wat de regeling probeert te doen |
| --- | --- |
| Gepland rustkwartier | De extra vraag boven de prognose opvangen als de acculading dat toelaat. De piekopvang stopt standaard bij 20% en mag vanaf 21% weer beginnen. De piek begint vanaf 500 W extra vraag en eindigt bij 100 W of minder zodra de metingen de daling bevestigen. |
| Gepland ontladen voor het huis | De gemeten huisvraag volgen en het vermogen aanpassen als de netafname of teruglevering verandert. |
| Gepland laden | De regeling kan eerder beoordelen hoeveel laadvermogen nog past. |
| Handmatige bediening, verkoop aan het net of alleen uitlezen | De bestaande werkwijze blijft gelden. |

**Wanneer mag de accu eerder bijsturen?**

1. De omvormer bevestigt de huidige ontlaadopdracht van minstens 50 W. Het gemeten AC-vermogen volgt die opdracht met een afwijking van maximaal 45 W.
2. Home Assistant onthoudt sinds wanneer het vermogen stabiel is. De P1-meter en de omvormer moeten elk een actuele meting leveren van minstens 3,2 seconden na het begin van die periode, de opdracht én de bevestiging. Een nieuwe opdracht start deze controle opnieuw.
3. Bij een afwijking van minstens 100 W ten opzichte van het netdoel kan de regeling dan al bijsturen. De controle op de acculading, de grenzen van de accu en de omvormer en de stroomgrenzen van groep en aansluiting blijven actief.

De 3,2 seconden zijn een controle op de meetvolgorde. Als de accu al een tijd stabiel levert, hoeft de regeling bij een nieuwe piek die tijd niet opnieuw af te wachten. Bij een meetgat, een ontbrekende bevestiging of een nog veranderend vermogen blijft de bestaande bewaking gelden. De oude tijdgrens van 15 seconden voor het beoordelen van een opdracht blijft beschikbaar. Die grens geeft op zichzelf geen toestemming om te ontladen.

**Zelf controleren.** Bekijk in Home Assistant de geschiedenis van `sensor.vp_grid_power` (netafname positief), `sensor.vp_confirmed_setpoint` (ontladen negatief) en `sensor.vp_battery_power` (werkelijke afgifte positief). `sensor.vp_peak_tracking` toont het gevolgde ontlaadvermogen in watt zodra de metingen overeenkomen. Een waarde van 0 W betekent dat de regeling op dat moment geen stabiele ontlading bevestigt. Dit is geen vermogensopdracht. Korte netafname of teruglevering blijft mogelijk tijdens het op- en afregelen.

## Wisseling van het plan en hervatten na 0 W

**Om middernacht.** Als alleen de volledige vorige dag uit de prijsbron verdwijnt, controleert VitaPower de bron, het contractinterval en alle begin- en eindtijden en bedragen van de nieuwe dag. Komen die exact overeen, dan blijft de bestaande prijslijst staan. De eerdere koppeling van het plan aan die lijst blijft zo geldig. Een ontbrekend kwartier, andere prijs of gewijzigde bron krijgt de normale controle. Geen enkele plantermijn wordt verlengd.

**Nieuwe piek na 0 W.** Ook in een automatisch rustkwartier kan de regeling de stabiele rustmeting gebruiken. Na de bevestigde nulopdracht moet de accu binnen 45 W van nul blijven en de netafname minstens 100 W zijn. De P1-meter en omvormer moeten elk minstens 3,2 seconden verder zijn dan het begin van de rust, de opdracht en de bevestiging. De netafname én de voor het accuvermogen gecorrigeerde vraag moeten minstens 500 W boven de prognose liggen. Een nieuwere, afwijkende bronmeting houdt de stap tegen. De drempel van 100 W voor een al lopende piek kan geen nieuwe piek starten.

**Teruglezen van een opdracht.** De driver heeft drie seconden voor het wachten op de verbinding, de voorafgaande controle en het schrijven. Alleen na een voltooide schrijfactie kan de aansluitende controlelezing bij voldoende resterende looptijd tot één seconde vanaf het begin van die lezing krijgen. Bij overschrijding van de oorspronkelijke drie seconden toont de diagnose `late_ack_ms`. De driver beoordeelt dan ook de actuele toestemming opnieuw. Bij twijfel over de opdracht, het antwoord of de toestemming blijft de vrijgaveprocedure gelden.

**Meting vlak voor de tijdgrens.** Bij een bevestigde automatische ontlading van 50 tot en met 3.680 W kan een nieuwe AC-meting in de laatste halve seconde van de volgperiode van 2,5 seconden meteen worden overgenomen. Beide vermogensmetingen moeten binnen 45 W van de opdracht liggen, met hoogstens 2,5 seconden tussen de bronmeldingen. De bevestiging en de P1-waarden voor vermogen, spanning en stroom moeten al overeenkomen met de bron. De kopie behoudt de oorspronkelijke meettijd. Er is geen extra Modbus-verzoek of rechtstreeks regelcommando.

**Onderbrekingen onderzoeken.** De driverdiagnose bevat onder `bus_timing` de laatste trage bewerkingen en de AC-intervallen boven drie seconden. Vergelijk de tijd vóór de aanvraag met de wachttijd voor toegang en de tijd op de verbinding. Een lang interval kan ook ontstaan terwijl er geen bekende bewerking op de verbinding loopt. Resttijd is geen bewijs voor een netwerkstoring. De melding `completed` geeft aan dat de bewerking zelf is afgerond. Controleer bij optionele registers ook de foutstatus in `extra_registers`. Bij een onbruikbare AC-meting geeft `invalid_ac_reason` aan of het uitlezen mislukte, de ontvangsttijd ontbrak of ongeldig of te oud was, of het vermogen onbruikbaar was. De controles in `dispatch_trace.incident_windows` vermelden ook of de firmware op dat moment bevestigd was (`firmware_verified`). Controleer tijdstippen en vermogens voor je de diagnose deelt.

In de lokale automatische stand toont de entiteit voor het gevraagde vermogen bij `start_readings_until` de uiterste bruikbare tijd van de meetset in Unix-seconden. Bij nul of een verlopen waarde wacht een nieuwe automatische nulopdracht na vrijgave. De driver blijft elke opdracht zelfstandig controleren.

**Begin van een piek.** In `peak_timing.small_start` volgt de diagnose bij een automatisch rustplan met bevestigd 0 W de eerste overschrijding van 500 tot minder dan 1.000 W boven de prognose. Een volledig nieuwe P1-meetset binnen 1,5 seconde telt als `gone` onder 500 W, `small` van 500 tot minder dan 1.000 W of `large` vanaf 1.000 W. Een gewijzigd of niet meer vergelijkbaar plan krijgt `plan_changed`. Een ontbrekende of te late volgende geldige set telt als `missing`. De waarnemer kan geen opdracht aan de accu geven.

**Na vrijgave.** Bij automatisch ontladen voor het huis kan de nulopdracht al vóór de overname zijn verstuurd. De snelle hervatting telt vanaf het moment dat de sturing weer actief is en de nulopdracht opnieuw is bevestigd. De omvormer moet in rust zijn (binnen 45 W van nul) en het huis moet minstens 100 W afnemen van het net. Na het begin van de stabiele meting moeten zowel P1 als de omvormer minstens 3,2 seconden verder zijn. Eerdere metingen tellen niet mee. De tijd op de klok alleen is onvoldoende.

**Terugkijken.** Bij `sensor.vp_prijsovergang` zie je de datum en de eerste vergelijking in de eerste minuut van de dag. `behouden` betekent dat alle getoetste kwartieren overeenkwamen. `niet_gemeten` betekent dat die vergelijking ontbreekt. Dit bewijst op zichzelf geen doorlopende stroomlevering. Kijk in de geschiedenis van `sensor.vp_regelstatus` ook naar `plan_check` (bijvoorbeeld `overdracht`, `prijsversie` of `geldigheidsduur`) en `idle_evidence` (bijvoorbeeld `nul_onbevestigd`, `wacht_op_p1` of `wacht_op_ac`). Dit laatste veld geeft alleen de meetvoorwaarden voor snellere hervatting weer. Vergelijk altijd de opdracht, de bevestiging en het gemeten accuvermogen.

**EMHASS is even bezet.** Weigert EMHASS de planberekening met HTTP 429? De planner laat de eerste weigering nog niet als mislukt plan zien. Hij wacht eerst één seconde en bij een tweede weigering twee seconden. Vraagt EMHASS via `Retry-After` om langer te wachten, dan respecteert de planner die termijn. Alleen in de eerste zes seconden kan hij een nieuwe poging beginnen. Hij bouwt de invoer opnieuw op met actuele meetwaarden en controleert onder meer sessie, tarieven, stand en grenzen. De pogingen delen hetzelfde tijdsbudget van 45 seconden voor de berekening.

Bij herstel zie je op `sensor.vp_plan` de waarde `candidate_accepted_after_429` bij `activation_reason`. Alleen het rekenverzoek aan EMHASS wordt herhaald. De planner herhaalt geen opdrachten aan de accu. Bij aanhoudende weigeringen kan alleen een nog geldig en passend plan actief blijven. Zonder zo’n plan kan de regeling een opdracht stoppen.

**Handmatige bediening.** De planner kan de verwachte huisvraag bijstellen terwijl je **Laden**, **Ontladen**, **Rust** of **Verkopen** gebruikt. Die herberekening verandert je keuze niet. Bij verkoop uit de accu controleert de driver of dezelfde opdracht nog geldig is en of het vermogen ook binnen de actuele grenzen past. Bij **Alleen accuoverschot** kan de nieuwe raming de ruimte voor verkoop verkleinen. Een opdracht die je intussen hebt vervangen of gestopt krijgt geen nieuwe toestemming.

**Automatische bediening.**

EMHASS kan de verwachte afname bijstellen terwijl de driver een opdracht verwerkt. Als beide plannen ontladen voor het huis vragen, volgt de regeling het gemeten verbruik. Vanaf 0.6.5 hoeft een gewijzigde prognose dan niet altijd een tussenstap via 0 W te geven.

Deze uitzondering geldt alleen voor een eigen, bevestigde ontlading in **Automatisch** met **Vooruit plannen** en netverkoop **Uit**. De regelaar toetst opnieuw of de gemeten huisvraag de opdracht dekt, het omvormervermogen overeenkomt en de ondergrenzen gelijk blijven. Het plan, de sessie, het profiel, het apparaat en alle stroom- en vermogensgrenzen moeten geldig blijven. Bij twijfel vervalt de uitzondering. Een overgang naar rust of laden blijft een reden om de eerdere ontlading te stoppen.

Na een bevestigde 0 W kan de regeling een nieuwe ontlading voor het huis eerder beoordelen. Daarvoor moeten de P1-meter en de omvormer na minstens 3,2 seconden stabiele metingen opnieuw een actuele waarde leveren. Het gemeten AC-vermogen moet binnen 45 W van nul liggen en de netafname moet minstens 100 W zijn. Een onderbreking van dit bewijs laat de wachttijd opnieuw beginnen. De sensor `binary_sensor.vp_idle_import` geeft alleen de meetvoorwaarde aan. De opdracht moet ook dan alle gebruikelijke controles doorlopen.

## Vooruit plannen en een avondoverschot verkopen

Kies op het volledige dashboard **Automatisch** en onder **Planningsstrategie** de optie **Vooruit plannen**. EMHASS vergelijkt de bekende kwartieren van vandaag en, zodra de volledige tarieven en prognoses beschikbaar zijn, morgen. Hierdoor kan de accu voor een dure ochtend laden, het huis tijdens die ochtend voeden en tussen twee dure perioden opnieuw uit het net laden. De kosten, het verwachte verbruik, de rendementen en de beschikbare capaciteit bepalen het laadniveau. Iedere berekening begint met de gemeten acculading. Een handmatige laadbeurt verandert die beginstand. De planner leert daar geen persoonlijke prijsgrens uit. **Prijsbanden** blijft de standaard bij een bestaande of nieuwe installatie.

1. Controleer in de installatiehulp het **teruglevertarief**. Gebruik voor deze optie uitsluitend de vergoeding die je daadwerkelijk krijgt voor levering **uit de accu**, ook 's avonds. Neem alleen toeslagen mee waarop die levering recht geeft. Staat er een schatting, een PV-bonus die alleen voor zonnestroom geldt of je volledige inkoopprijs terwijl je die niet vergoed krijgt, laat **Netverkoop** dan op **Uit**.
2. Vul op het dashboard je **extra reserve** in kWh in. De standaard is 0,5 kWh boven het voorspelde bruto huisverbruik, inclusief geplande apparaten. Voor verkoop reserveert de regeling dit verbruik vanaf het huidige kwartier tot ten minste middernacht en vervolgens tot het eerstvolgende bruikbare goedkope laadvenster. Ze telt verwachte zon in deze reserve als nul en respecteert zowel de ingestelde als de gemeten SOC-ondergrens. Een prognose blijft een schatting.
3. Voor een handmatige verkoop kies je **Alleen met knop**. Open **Accubediening → Verkopen**. Heb je geen kooksensor en is die instelling nog onbekend? Kies dan **Geen kooksensor gebruiken**. Hiermee bewaar je alleen die keuze. Een gekoppelde kooksensor moet bereikbaar zijn en al minstens vijf minuten uit staan. De kaart toont je vóór het starten welke voorwaarden nog ontbreken.
4. Controleer het vermogen en wanneer de opdracht moet stoppen. Bij **Alleen accuoverschot** blijft de berekende avondreserve behouden. Druk op **Start nu** om daadwerkelijk een verkoopopdracht te geven. Met **Einde van dit kwartier** stopt de opdracht uiterlijk op de eerstvolgende kwartiergrens. **Netverkoop → Uit** stopt de verkoop eerder. Gebruik **Ontladen** om het huis te voeden.
5. Wil je automatisch verkopen, kies dan **Automatisch na koken**. Vul bij **Kooksensor** eventueel een `binary_sensor` in die gedurende de hele kooksessie aan blijft. Na een waargenomen kooksessie en vijf minuten onafgebroken uit registreert Home Assistant het einde. Een nieuwe kooksessie blokkeert verkoop onmiddellijk. Heb je eerder bevestigd dat je geen kooksensor gebruikt? Meld dan het einde van het koken met **Koken klaar voor vandaag** of koppel die knop aan een eigen automatisering. Die melding vervalt om middernacht en bij een herstart.

De oudere kwartierknop en automatische verkoop gebruiken onderstaande economische toets. De nieuwe bediening biedt daarnaast een tijdelijke opdracht met een eigen eindtijd. Bij vast of maximaal verkopen kan de gebruiker na een waarschuwing per opdracht de economische toets en de berekende avondreserve loslaten. Het ingestelde minimum, de apparaatgrenzen en de veiligheidscontroles blijven altijd gelden.

De kwartiergrafiek toont bij een geschikt kwartier de berekende SOC-verkoopgrens. De actuele SOC en de fysieke vermogensgrenzen bepalen hoeveel extra naar de gemeten accufase mag. Bij drie fasen kan een deel hiervan elders in de woning worden verbruikt. Zonneproductie die al terugloopt naar het net, telt mee bij het bereiken van het doelvermogen.

De vergelijking gebruikt de volgende bekende goedkope inkoopprijs en beide omzettingsrendementen. Zonder voldoende laadruimte en prijsgegevens voor morgen, bij een niet-positieve vergoeding of bij onvoldoende marge is er geen verkoop. De toets schat de vervangingskosten van de energie. Historische aanschafkosten van de verkochte kWh en slijtagekosten worden niet bijgehouden. De gewone EMHASS-reeks in de grafiek toont het huishoudplan. De extra verkoop wordt tijdens het kwartier begrensd met de actuele meting.

## 1. EMHASS verbinden

1. Installeer EMHASS als Home Assistant-app of gebruik een bestaande EMHASS-server. Gebruik voor deze uitgave **EMHASS 0.21.0**. De parser is gecontroleerd met het antwoord van een echte berekening op deze versie. Een werkende EMHASS-basisconfiguratie met Home Assistant-verbinding is vereist. Configureer één AC-gekoppelde batterij en kies de tijdzone van Home Assistant.
2. Download voor de planning het aanvullende pakket `Home-Assistant-installatie.zip` van dezelfde versie. Volg de [installatiehandleiding](installatie.md) om de benodigde plannerbestanden zelf te plaatsen. Controleer je keuzes in de **VitaPower installatiehulp** en verwerk de getoonde wijzigingen zelf in `planner/config.json`. Vul de toegangstokens alleen in op je eigen Home Assistant. Deel ze ook niet in een screenshot of foutmelding.
3. Vul bij de Home Assistant-verbinding (`ha_url`) het adres van HA Core in, bereikbaar vanuit HA Core zelf. Standaard is dat `http://127.0.0.1:8123`. Gebruik het juiste HTTPS-adres wanneer je TLS op Core hebt ingesteld. Maak onder je gebruikersprofiel in Home Assistant een langlevend toegangstoken aan voor `ha_token`. Het moet de opgegeven sensoren kunnen lezen en, afhankelijk van je prognosekeuzes, de acties `recorder.get_statistics` en `forecast_solar.get_forecast` mogen gebruiken.
4. Vul bij de EMHASS-verbinding (`emhass_url`) het directe adres van de EMHASS-webserver in. Voor de gebruikelijke Home Assistant-app is het voorbeeldadres `http://5b918bf2-emhass:5000`. Controleer de hostnaam en poort van jouw app. Vul in `emhass_token` het API-token uit EMHASS in. Een dashboard- of ingress-URL werkt hier niet.
5. Controleer na wijziging van de pakketten in Home Assistant de configuratie en laad de pakketten volgens de hoofdhandleiding. Bij latere wijzigingen aan alleen `config.json` leest de eerstvolgende berekening de nieuwe waarden.

Het enige EMHASS-eindpunt dat de code aanroept is `POST /api/v1/dry-run/naive-mpc-optim`. Dit rekent echt, geeft de tijdreeks van de optimizer terug en overschrijft een eventuele andere EMHASS-planning niet. De berekening doet geen aanroep naar de accu. [EMHASS dry-run-API](https://emhass.readthedocs.io/en/latest/dry_run.html) · [Gegevens aan EMHASS meegeven](https://emhass.readthedocs.io/en/latest/passing_data.html)

## 2. Je eigen model en tarieven invullen

| Instelling in `model` | Betekenis |
|---|---|
| `capacity_wh` | Nominale opslagcapaciteit in Wh, bijvoorbeeld 8000 voor 8 kWh |
| `charge_w`, `discharge_w` | Gemodelleerd maximaal AC-vermogen in watt, voor deze VitaPower tot 3.680 W per richting. Vul voor jouw configuratie de werkelijk toegestane waarden in |
| `grid_w` | Gepland budget voor totale netafname. Een al hogere huisvraag geeft geen extra laadruimte |
| `soc_min`, `soc_max` | Onder- en bovengrens in procent. Stem deze af op je hardware |
| `charge_efficiency`, `discharge_efficiency` | Afzonderlijke rendementen tussen 0 en 1 |
| `use_control_limits` | Bij uitgeschakelde fysieke bediening gebruikt `false` de modelwaarden en betrekt `true` de vier ingestelde stroom- en vermogensgrenzen bij het proefplan. Bij ingeschakelde fysieke bediening gelden de vier helpers altijd |

De getallen uit het voorbeeld zijn een simulatiemodel. Neem de modelgrenzen van je eigen batterij en installatie over. De planner rekent voor de accugroep met de ingevulde amperes bij 230 V, tot maximaal 16 A. Voor de hoofdaansluiting past hij een stuurruimte van 0,5 A toe, op de laagste van de gekozen zekering per fase en de lokale stroomlimiet. Het oude profiel blijft begrensd op 24,5 A. De fysieke regelaar controleert daarnaast de actuele spanning, stroom, accugrenzen en het huisverbruik. Bij 222 V aan de omvormer geeft een accugroep met 16 A bijvoorbeeld maximaal ongeveer 3.550 W laadadvies, ook als 3.680 W gepland is. Een bestaande installatie behoudt de gekozen modelgrens en lokale instellingen. De planner kan de in Energy Life gekozen laadgrens niet uitlezen. Onder [Energy Life op het dashboard](dashboard.md#energy-life) kun je de laad- en ontlaadgrens voor de planning doorgeven. [Praktijkmeting en rekenvoorbeeld](hardware.md#laadgrens-in-energy-life) Bij een ontbrekende benodigde limiet geeft de planner `invalid`.

De **inkoopprijs** komt uit de prijsbronselector op het dashboard. De planner controleert of de bron op `sensor.vp_prices` overeenkomt met de selectie. Hij deelt alleen een **volledige lokale prijsdag** in. Op een gewone dag vallen de 34 goedkoopste kwartieren in laag en de 29 duurste in hoog. De rest is midden. De aantallen passen zich aan bij zomer- en wintertijd. Bij een gelijke prijs telt het vroegste kwartier eerst. Bij een uurcontract rangschikt de planner de 23, 24 of 25 echte afrekenuren. Alle vier de kwartieren binnen zo’n uur krijgen dezelfde band. Als de prijs een hele uurprijsdag gelijk blijft, valt de dag in midden. Een onvolledige dag morgen verkort de horizon tot vannacht. Een onvolledige dag vandaag of nog maar één bekend rekenkwartier levert geen geldig schema op.

Stel de **terugleververgoeding** afzonderlijk in. Het voorbeeld gebruikt expliciet € 0/kWh. Voor een vaste vergoeding wijzig je `export_price.eur_kwh`. Voor wisselende vergoedingen stel je `"export_price": {"mode": "slots", "entity": "sensor.mijn_teruglevertarieven"}` in. Die sensor bevat kwartieren met `price` in €/kWh. Gebruik de vergoeding die op jouw contract van toepassing is. De keuze van inkoopleverancier zet dit bedrag niet automatisch om.

## 3. Je huisverbruik en zonneproductie voorspellen

**Huishoudhistorie.** Stel `load.mode` in op `history` en koppel `load.history_entity` aan het werkelijke bruto huisverbruik in **W**, exclusief laden en ontladen van de accu en inclusief het gedeelte dat zonnepanelen direct aan het huis leveren. Gebruik een vermogenssensor met Home Assistant-statistieken (doorgaans `state_class: measurement` en Recorder ingeschakeld). Een netto P1-meter op zichzelf is hiervoor ongeschikt. Controleer de geschiedenis van de gekozen sensor rond een laadmoment. Het inschakelen van geforceerd laden hoort daar geen even grote sprong te veroorzaken.

De planner leest 5-minutengemiddelden uit Recorder. Voor elk toekomstig kwartier zoekt hij dezelfde lokale kloktijd op eerdere dagen. Hij neemt de laatste drie beschikbare waarden van hetzelfde dagtype (werkdag of weekend); bij ontbrekende waarden valt hij terug op het andere dagtype. Elk historisch kwartier moet drie geldige gemiddelden hebben. Ontbreekt een tijdstip, dan zoekt de planner bij de driedagenmethode eerst in oudere complete kwartieren. Vervolgens gebruikt hij de mediaan van gemeten huisvermogens op hetzelfde klokuur, of de mediaan van recente kwartieren. Bij de eerste installatie zonder statistieken gebruikt hij een actuele meting van de gekozen bruto huismeter (maximaal vijf minuten oud) als voorlopig basisverbruik. De kwartierdetails vermelden de schattingsbron. De prognose wordt opnieuw berekend zodra het plan wordt vernieuwd. Bij actieve automatische vooruitplanning vergelijkt de regeling het gemeten netto huisvermogen en de acculading met het plan. Een afwijking vanaf 500 W of 2 procentpunt die 20 seconden aanhoudt kan een extra berekening starten, met minimaal 45 seconden sinds het begin van de vorige berekening. De correctie op basis van het gemeten nettovermogen geldt voor het huidige kwartier. Het resterende plan wordt vanuit de actuele acculading opnieuw geoptimaliseerd.

Je kunt ook zelf een prognose kiezen:

- `"load": {"mode": "slots", "entity": "sensor.mijn_huisprognose"}` gebruikt je eigen kwartierprognose.
- `"load": {"mode": "hourly_profile", "hourly_w": [...]}` gebruikt 24 door jou ingevulde gemiddelde vermogens in watt. Waarde 0 hoort bij het lokale uur 00:00–01:00. Neem een herkenbaar avondverbruik op. Dit profiel leert niet bij uit metingen.

**Een andere huismeter na een verbouwing of installatie.** Als de oude meter het brutoverbruik vóór de wijziging goed weergaf, kun je bij `previous_three_days` beide statistiekreeksen gebruiken. Geef in het lokale bestand `planner/config.json` de oude vermogensstatistiek en twee tijdstippen met tijdzone op. `previous_until` is het eerste meettijdstip dat je uit de oude reeks weglaat. `current_from` is het eerste betrouwbare meettijdstip van de nieuwe reeks. Onbetrouwbare tussenliggende metingen tellen zo niet mee.

```json
"load": {
  "mode": "history",
  "history_method": "previous_three_days",
  "history_entity": "sensor.nieuw_bruto_huisvermogen",
  "history_transition": {
    "previous_entity": "sensor.vorig_bruto_huisvermogen",
    "previous_until": "2024-06-10T00:00:00+02:00",
    "current_from": "2024-06-10T14:20:00+02:00"
  },
  "cooking_hours": [17, 19]
}
```

Voor de basisvraag weegt elke beschikbare dag even zwaar, ook bij onvolledige kwartieren. In deze modus eindigt de vooruitblik vóór het eerste kwartier waarvoor alle drie de eerdere dagen ontbreken. Minstens twee opeenvolgende kwartieren zijn nodig voor een plan. De kookmarge gebruikt alleen complete avondblokken uit de nieuwe reeks en telt uitsluitend bij nog te beginnen kwartieren extra vraag op. Na het verstrijken van het historische zoekvenster vraagt de planner alleen de nieuwe vermogensstatistiek op.

**Extra laden voor onverwachte huisvraag.** EMHASS berekent eerst het gewone huishoudplan. De planner zoekt vervolgens extra laadruimte vóór een periode met duurdere huisvraag. Hij gebruikt daarvoor bij voorkeur beschikbaar zonoverschot, of goedkope netstroom als het prijsverschil het omzettingsverlies dekt. Alle gewone ontlaadkwartieren blijven in dit plan staan. Ook een later geplande laadbeurt moet binnen het maximale accuniveau passen.

Per periode tot een volgende laadkans begint de berekening bij 0,5 kWh extra huisverbruik. De vier grootste positieve afwijkingen van de verbruiksprognose binnen die periode kunnen dat verhogen, tot maximaal 20% van de nominale accucapaciteit aan extra opgeslagen energie. De kwartiergegevens bevatten het gewone en het extra laadvermogen (`ordinary_power_w`, `reserve_charge_w`), het netaandeel daarvan (`reserve_grid_w`) en de verwachte acculading met en zonder de extra laadbeurten.

Een nieuwe installatie of overstap begint met 0 kWh apart opgebouwde reserve. Bij volgende berekeningen telt alleen de gemeten accutoename boven de gewone laadbeurt mee, begrensd door het geplande extra vermogen en de verstreken tijd. Onverwacht extra verbruik kan deze energie weer aanspreken. De planner bewaart één lokale meting in `planner/piekreserve.sqlite3` zodat een herstart geen bestaande lading als nieuw opgebouwde reserve boekt.

Bij geplande rust beoordeelt de pieksensor elke twee seconden de netmeter en het accuvermogen. Met een geldig automatisch plan kan de vermogensregeling elke seconde rekenen. Vanaf 500 W boven de oorspronkelijke netto huisprognose kan de accu de extra huisvraag leveren. Zodra het verschil tot 100 W of minder daalt stopt die ingreep. Bij gepland laden mag een kleine, bevestigde ontlading met passende afgifte het laden niet blijven blokkeren als de extra vraag onder 500 W blijft. Bij een grotere of nog niet geleverde opdracht beoordeelt de regeling eerst de gewone afbouw en het herstel. De normale controle op het eerdere vermogen en de beschikbare ruimte blijft gelden voordat de accu gaat laden. Vier seconden na het einde van de gemeten piek vraagt Home Assistant een nieuw plan aan. De sensor **VP huispiek** toont wanneer de regeling zo'n afwijking ziet. Handmatige Rust heeft voorrang.

De aparte [grens voor onverwachte huispieken](dashboard.md#onverwachte-huispieken) bepaalt of de accu voor die extra vraag mag ontladen. Detectie en herplanning blijven werken tijdens een blokkade. De planner kan een later kwartier voor gewone ontlading benutten tot de normale reserve. De piekgrens verhoogt de minimumlading van het plan niet.

De pieksensor en de vermogensregeling beoordelen hiervoor dezelfde terugkoppeling. Tijdens een recente vermogensverandering kan de accumeting al de nieuwe afgifte tonen terwijl de netmeter nog de vorige situatie beschrijft, of andersom. Een schijnbare daling onder de piekdrempel mag de lopende opdracht dan niet voortijdig afbreken. De bestaande begrensde meetbewaking bepaalt eerst of de verandering bruikbaar is. Daarna gelden steeds de actuele SOC-, accu-, groep- en hoofdzekeringgrenzen. Zodra de metingen een echte beëindiging van de extra vraag ondersteunen, stopt de piekondersteuning.

**Kookmarge.** Bij historische voorspelling zoekt `"cooking_hours": [17, 19]` de hoogste eerder gemeten vraag over de overeenkomstige dure kwartieren van één avond. Hiervoor moeten ten minste twee complete avondblokken uit de afgelopen zeven dagen beschikbaar zijn. Alleen het deel boven de huisprognose wordt bijgeteld. Zo kan EMHASS eerder laden voor een verwachte avondpiek. Deze extra verwachte vraag is geen garantie voor een vaste hoeveelheid resterende energie. Gebruik `[]` als je geen kookmarge wilt.

**Apparaten.** Bij `additional_load_entities` kun je meerdere sensoren met geplande *extra* vermogens opnemen. Bijvoorbeeld een sensor die na het sluiten van de vaatwasserdeur de kwartieren van het gekozen programma aanbiedt. De planner telt alleen opgegeven kwartieren bij de basisvraag op. Een lege lijst betekent dat er niets gepland staat. Voorkom dubbeltelling als de bestaande huisprognose dit apparaat al meerekent. De huishoudspecifieke programmadetectie en de bediening van apparaten vallen buiten het pakket. Zo kan iedere gebruiker zijn eigen integraties koppelen.

**Zonneprognose.** Het voorbeeld gebruikt het uurprofiel van Forecast.Solar. Zoek onder **Ontwikkelaarstools → Acties** naar `forecast_solar.get_forecast`, kies je installatie en lees in de YAML-weergave de waarde van `config_entry` af. Ieder uurvolume in Wh wordt als gemiddeld vermogen verdeeld over de vier kwartieren. Ontbrekende uren binnen een gepubliceerde Forecast.Solar-dag tellen als nul. Ontbrekende dagen verkorten de horizon. Bij **Solcast PV Forecast** selecteer je de totale dagsensoren voor vandaag en morgen. De planner verdeelt elk halfuur met gemiddeld 1,2 kW over twee kwartieren van elk 1.200 W. Een gat verkort de horizon. [Account en API-sleutel instellen](start.md). Andere keuzen:

- `"pv": {"mode":"slots","entity":"sensor.mijn_pv_prognose"}` voor je eigen kwartierprognose.
- `"pv": {"mode":"no_pv"}` voor een woning zonder zonnepanelen of een bewuste simulatie met nulproductie.

Een bronsensor in modus `slots` heeft een geldig state en dit **lijstattribuut**. Gebruik getallen in watt en tijdstippen met tijdzone. Voor een tarief heet het waardeveld `price`. Een ontbrekend kwartier in een vereiste energie- of tariefreeks begrenst het plan. Een ontbrekend kwartier bij een extra apparaatreeks betekent nul extra belasting.

```yaml
slots:
  - start: "2026-01-12T17:00:00+01:00"
    end: "2026-01-12T17:15:00+01:00"
    power_w: 1450
  - start: "2026-01-12T17:15:00+01:00"
    end: "2026-01-12T17:30:00+01:00"
    power_w: 800
```

## Apparaatcycli en drogen na het wassen

De planner kan metingen van wasmachine en droger zelf verwerken, plus een optioneel gepland vaatwasprogramma. Kopieer na installatie `planner/apparaten.example.json` naar `planner/apparaten.json` op je eigen Home Assistant en vervang iedere voorbeeldwaarde. Alleen het laatste bestand schakelt deze rekenstap in. De voorbeelden bevatten fictieve entiteiten en programmakeuzes. Alle metingen blijven in de eigen Home Assistant.

- **Huismeting.** Kies bij `current_load_entity` een actuele bruto huismeter in watt, met vijfminutenstatistieken. `load_max_age_seconds` begrenst de ouderdom. Het lopende kwartier begint met de actuele totale vraag. Voor toekomstige kwartieren neemt de planner de gekozen huisprognose als basis.
- **Programmabronnen.** Vul voor beide machines de ruwe toestanden en de entiteiten voor fase, totale duur in minuten en verwachte eindtijd met tijdzone in. Geef bij `energy_entity` een kWh-sensor of numerieke helper, of gebruik in plaats daarvan een getal bij `energy_kwh`. `finished_states` geeft het werkelijke einde aan. `idle_states` kan een lopende droger daarnaast vrijgeven. Tijdvelden met `_minutes` zijn minuten. De eindtolerantie begrenst hoe ver een gemelde eindtijd boven de totale programma­duur mag liggen.
- **Startregistratie.** Als het apparaat zijn laatste werkelijke start als blijvende tijdstempelsensor aanbiedt, selecteer je die. Anders maak je per machine een datum- **en** tijdhelper en een automatisering uit de meegeleverde blueprint **VitaPower · registreer een nieuwe apparaatcyclus**. Kies de ruwe rust- en startfasen, programmaduur, verwachte eindtijd en de eigen helper. Bij een overgang van rust naar starten wordt het begintijdstip opgeslagen. Nieuwe status-, duur- en eindmeldingen vragen een vers plan aan. De blueprint bedient alleen de starttijdhelper. Een lege, beschikbare helper bij een eerste inactieve cyclus belemmert de overige planning niet.
- **Wasprofiel.** Geef de duur en energie van de eerste fase als fracties op. Bij gelijke fracties is het vermogen gelijkmatig verdeeld. Gebruik `first_phase_states` voor de fase waarin de vroege energieverdeling nog geldt. Onder `programs` mogen eigen metingen staan, zoals `{"min_minutes": 80, "max_minutes": 82, "kwh": 0.7}`. De eerste passende duurreeks levert de cyclusenergie. Met een bekende start binnen de ingestelde tolerantie gebruikt de planner de mediaan van ten minste twee beschikbare bruto metingen uit de drie vorige vijfminutenblokken.
- **Volgende droogbeurt.** `followup.transfer_minutes` is de tijd tussen beschikbare was en geplande droogstart, `expected_minutes` de verwachte duur en `wait_minutes` het venster waarin een nog onbevestigde droogstart aannemelijk blijft. Iedere nieuwe herkende was krijgt één plaats in de rij. Een echte droogstart neemt de oudste passende was over. Andere beurten schuiven door tot de droger vrij is. Bij late meldingen kan een gecorrigeerd waseinde een eerder waargenomen droogstart alsnog bevestigen.
- **Vaatwasser.** Laat het blok `dishwasher` weg als je geen eigen startplanner hebt. Anders telt een geplande start alleen als aan alle statusvoorwaarden onder `when` is voldaan. Specificeer duur en energie van het geplande programma. Het pakket plant of start de vaatwasser zelf niet.
- **Dubbele vraag voorkomen.** De module berekent voor elk kwartier de overlap van de cycli met de bestaande huisprognose. Daarbij gaat de al gemeten actuele vraag voor en wordt de toekomstige vraag alleen verhoogd voor zover het berekende apparaatverbruik daarboven uitkomt. De bestaande kookmarge volgt na deze stap. Gebruik `additional_load_entities` alleen voor andere extra verbruikers. Voer dezelfde cycli niet nogmaals aan in een al gecorrigeerde huisprognose.

De planner bewaart zijn wachtrij en de laatst verwerkte starttijden in de lokale `planner/vp_appliance_queue.sqlite3`. Een ontbrekende verplichte bron of ongeldige actieve eindtijd levert een ongeldig plan op. De laatste goed verwerkte wachtrij blijft dan beschikbaar. Na een procesherstart gaat de planner daarmee verder. Was de onderbreking langer dan `max_observation_gap_minutes` en is intussen een nieuwe start geregistreerd, dan moet je eerst de werkelijke wachtrij vergelijken. Begin bij eerste ingebruikname bij voorkeur wanneer beide machines stilstaan en er geen was op de droger wacht.

**Wissel van apparaten of herstel na gemiste start.** Zet de fysieke bediening uit en pauzeer de berekening (ook eventuele startblueprints). Bewaar een kopie van de huidige database, samen met eventueel aanwezige SQLite-bijbestanden. Corrigeer eerst de starttijdhelpers. Je kunt met een lege nieuwe database beginnen zodra er geen open cycli zijn, of in `apparaten.json` met `initial_queue` de bevestigde beginstand meegeven. Die wordt uitsluitend gebruikt zolang de nieuwe database nog geen checkpoint bevat. Voorbeeld van een lege beginstand:

```json
{"last_wash": 0, "last_dry": 0, "free_at": 0, "active": false, "pending": []}
```

Gebruik UNIX-seconden voor `last_wash`, `last_dry` en `free_at`. Elke open wasbeurt in `pending` heeft een unieke `id` (werkelijke wasstart) en `ready` (bekend of verwacht waseinde), van oudste naar nieuwste. Geef de bewaarde database een andere naam voordat je de nieuwe beginstand gebruikt. Hervat eerst de planning met fysieke bediening uit en controleer de open beurten en eerstvolgende kwartieren.

## 4. Het resultaat controleren

Open `sensor.vp_plan` in **Ontwikkelaarstools → Toestanden**. Verwacht `ready`, `valid: true`, de gekozen `price_source` en bij `slots` ten minste het huidige en volgende kwartier. Controleer **prijs**, **load_w**, **pv_w**, **soc_end_pct** en **power_w**. Positief vermogen is gepland laden en negatief is gepland ontladen. Bij de strategie **Prijsbanden** geeft in midden een positief vermogen verwacht zonneoverschot aan. In hoog is het vermogen een verwachting van de huisvraag. De fysieke nul-op-de-meterregelaar volgt in dat tijdvak het werkelijk gemeten huisverbruik binnen zijn grenzen.

Vergelijk `session_id` met `input_text.vp_plan_session`. De attributen `solve_started_at` en `generated_at` tonen het begin en einde van de berekening in UTC. `prices_updated_at` vermeldt welke versie van de prijsgegevens is gebruikt. `valid_until` is het einde van het kwartier waarin de berekening startte. De overige rijen tonen de vooruitblik. Alleen de hiervoor beschreven korte overdracht mag de recent gecontroleerde lopende actie vasthouden; daarna is een berekening uit het nieuwe kwartier verplicht. Bij een mislukte berekening toont `candidate_status: rejected` de afwijzing en geeft `candidate_reason` de reden. Is het vorige plan nog zelfstandig geldig, dan blijven zijn oorspronkelijke tijden en `plan_revision` behouden en wordt `activation_reason: active_retained`. Anders publiceert de planner `invalid` met een lege planning. De planner verwerpt ook antwoorden waarbij het kwartier, de sessie of de prijsgegevens tijdens de berekening veranderen.

De sensor **VP regelstatus** (`sensor.vp_regelstatus`) bewaart een compacte momentopname zonder de grote lijst met kwartieren. De sensor geeft zelf geen opdrachten.

| Attribuut | Betekenis |
|---|---|
| `planned_intent`, `planned_w` | Wat de planner voor het kwartier heeft berekend |
| `proposed_w`, `requested_w` | Het actuele voorstel van de regelaar en de ingestelde opdracht |
| `readback_w` | De ruwe terugmelding, ook als de omvormer is vrijgegeven |
| `dispatch_status`, `confirmed_w` | De status van de externe bediening en de bevestigde opdracht. Bij vrijgave of ontbrekende bevestiging blijft `confirmed_w` leeg. |
| `measured_ac_w` | Het gemeten AC-vermogen. Positief betekent ontladen. Bij de opdracht en terugmelding betekent positief juist laden. |
| `p1_status` | De [kwaliteit van de P1-metingen](onderdelen.md#een-korte-onderbreking-terugzoeken) op het moment van de opname |
| `reason` | Onder meer uitgeschakeld, wachten op herstel, ontbrekend plan, SOC-grens of geplande rust. Bij `regelaar_nul` is de oorzaak niet verder vastgesteld. |
| `solver_min_soc_pct`, `reserve_credit_wh` | De ondergrens voor de berekening en de opgebouwde extra reserve |

**VP opdrachtstatus** (`sensor.vp_opdrachtstatus`) toont `Vrijgegeven` als de driver de bediening heeft teruggegeven en de omvormer meldt dat de externe sturing uit staat. De ruwe terugmelding kan dan 0 W zijn terwijl de omvormer zelfstandig laadt. `Bevestigd · 0 W` betekent dat de externe sturing actief is en een actuele terugmelding bij de nulopdracht past. Het gemeten vermogen kan nog even afwijken. Bij `Onbevestigd` ontbreekt een passende bevestiging. Bij `Onbekend` ontbreken betrouwbare gegevens over de actieve bediening.

| Signaal | Controle |
|---|---|
| HTTP 401 of 403 | Juiste token bij juiste server en rechten van de HA-gebruiker |
| HTTP 404 | Adres, poort, EMHASS-versie en ingeschakelde HA-integraties |
| HTTP 429 van EMHASS | EMHASS is bezet. VitaPower probeert de berekening maximaal twee keer opnieuw. Controleer bij herhaling of meerdere automatiseringen tegelijk rekenen. |
| Onvolledige dag / onvoldoende kwartieren | Bekijk `sensor.vp_prices.attributes.slots`, inclusief gepasseerde kwartieren van vandaag |
| Ontbrekende historie | Controleer de statistiek en eenheid van de huismeter of kies expliciet een externe prognose |
| Wachten op een verse SOC-meting | Controleer op `sensor.vp_soc` dat de bron na de start van Home Assistant gerapporteerd heeft en de meting hooguit vijf minuten oud is |
| Geen optimaal plan | Bekijk de EMHASS-log rond de berekening en controleer capaciteit, grenzen, tijdzone en prognoses |
Bij **Vooruit plannen** kan de accu in een gepland rustkwartier onverwacht zonoverschot opslaan. Elke twee seconden bepaalt de regeling het overschot uit de netmeter en het gemeten accuvermogen. Ze houdt 25 W marge. De planner vergelijkt de ingestelde terugleververgoeding met de vermeden inkoop voor de verwachte huisvraag vóór de volgende geplande laadperiode, inclusief laad- en ontlaadverlies. Bij gelijke waarde gaat het overschot naar het net.

# Het VitaPower-dashboard

De kaart **Accubediening** toont de actuele acculading, de bevestigde opdracht en het gemeten vermogen. Bij [handmatig laden](#het-laaddoel-kiezen) kies je één doel en berekent de regeling de omvormergrens.

De integratie levert de kaart voor **Accubediening** en de plangrafiek. Wil je een compleet dashboard in de zijbalk? Download de aanvullende `Home-Assistant-installatie.zip` van dezelfde uitgave. Kies in de installatiehulp **Zelf het statusdashboard toevoegen** voor de checklist en metingen, of **Planning en lokale sturing voorbereiden** voor de uitgebreide weergave. Plaats zelf het passende bestand (`vitapower-monitor.yaml` of `vitapower-dashboard.yaml`) en voeg het getoonde voorbeeld samen met je bestaande configuratie. Gebruik voor beide routes dezelfde dashboardsleutel `vitapower-accu`. Controleer de configuratie en herstart Home Assistant wanneer je klaar bent. [Installatiehandleiding](installatie.md)

**Nieuwe versie van de plankaart beschikbaar?** Sla openstaande wijzigingen eerst op. Met **Pagina herladen** ververs je het hele Home Assistant-venster op een moment dat jou uitkomt.

De vloeiende prijslijn en de achtergrond kleuren mee met het tarief. De blauwgrijze stippellijn toont de verwachte acculading op de procentas rechts. Beweeg over de grafiek voor de kwartierprijs en de gemeten of verwachte acculading op dat tijdstip. De legenda blijft ook zichtbaar wanneer een actie ontbreekt. Een paarse omtrek geeft een verkoopkans aan en een gevuld paars balkje geeft vrijgegeven verkoop aan.

Voor de volledige grafiek met **Samen**, **Vandaag**, **Morgen** en beide laadcurven installeer je zelf [Statistics Graph Chart Card](https://github.com/cataseven/Statistics-Graph-Chart-Card) via HACS. De plangrafiek gebruikt gegevens van de aanvullende planner. Je kunt het statusdashboard zonder deze kaart of planner gebruiken.

Elke gewijzigde versie van de VitaPower-kaart krijgt een eigen laadadres. Sla je werk op en laad een al geopend dashboard na een update opnieuw. Haal bij de overstap een oude moduleverwijzing weg zoals beschreven bij [Bijwerken](bijwerken.md).

Op een breed scherm staan de vier meters en de plangrafiek naast elkaar. Op een telefoon staan ze onder elkaar.

### Eerste keer verkopen

Controleer je teruglevertarief en kies bij **Prijsbron en regeling** voor **Alleen met knop**. Staat er **Kooksensor nog niet ingesteld**? Via **Instellen** kun je een `binary_sensor` koppelen. Heb je geen kooksensor, open dan bij **Accubediening** het venster **Verkopen** en kies eenmalig **Geen kooksensor gebruiken**. Dat kan in de stand **Automatisch** zonder lopende opdracht. Deze keuze slaat alleen je voorkeur op. Je controleert voortaan zelf of je klaar bent met koken en bevestigt de verkoop apart met **Start nu**.

Een verkoopkans in de grafiek geeft aan dat de planner een overschot verwacht. Bij een blokkade staat de reden in het verkoopvenster. Een gekoppelde kooksensor moet bereikbaar zijn en minstens vijf minuten uit staan. **Koken klaar voor vandaag** meldt het einde van het koken voor automatische verkoop en vervangt de keuze voor een kooksensor niet.

Wil je ook een kaart op je eigen dashboard, bijvoorbeeld de vijf knoppen onder je bestaande stroomprijsgrafiek? Kies hieronder een kaart en volg de stappen voor het plakken. Het statusdashboard gebruikt alleen ingebouwde kaarten. De kaarten voor planning en bediening gebruiken de entiteiten uit de plannen- en regelpakketten.

| Wat wil je zien? | Wat voeg je toe? |
|---|---|
| Een stand, tijdelijke opdracht of reserve kiezen | [Accubediening](#accubediening) |
| Hulp bij een ontbrekend onderdeel | [Installatiecontrole](#installatiecontrole) |
| Acculading, netvermogen, accuvermogen en zonneproductie of fasestroom | [Vier meters](#vier-meters) |
| Hoeveel energie de accu vandaag opnam en afgaf | [Dagtellers](#dagtellers) |
| Gekozen stand, leverancier, advies en terugmelding | [Prijsbron en actieve stand](#prijsbron-en-actieve-stand) |
| De prijs met de geplande laad- en ontlaadkwartieren | [Planningsgrafiek](#planningsgrafiek) |

## Een blok op je eigen dashboard plakken

1. Open je eigen dashboard en kies het **tabblad** waar je de kaart wilt. Klik rechtsboven op het **potlood**. Heb je alleen een automatisch opgebouwd dashboard, maak dan via **Instellingen → Dashboards → Dashboard toevoegen → Nieuw dashboard vanaf nul** een eigen dashboard. Je kunt dat bijvoorbeeld *Thuisaccu* noemen.
2. Gebruik je **Secties**? Klik op **+ Kaart toevoegen** in de gewenste **handmatige sectie**. Je kunt ook een nieuwe handmatige sectie maken. Bij een **Masonry**-weergave kies je **Kaart toevoegen** op het tabblad zelf.
3. Zoek in de kaartkiezer naar **Handmatig** (*Manual*), open de code-editor en vervang de voorbeeldtekst door **één volledig YAML-blok** hieronder. De eerste regel begint met `type:`.
4. Klik op **Opslaan**. Bij **Secties** kun je de kaart in bewerkmodus vasthouden en naar de gewenste positie slepen. Bij **Masonry** verdeelt Home Assistant kaarten over kolommen op basis van beschikbare ruimte. Voor een vaste volgorde op mobiel én desktop kun je meerdere kaarten samen in één **Verticale stapel** zetten en de volgorde binnen die stapel kiezen.
5. Herhaal dit voor andere kaarten en sluit af met **Gereed**. De bediening en planningsgrafiek gebruiken dezelfde lokale JavaScript-module uit de volledige installatie. Voor de status en de meters volstaan de ingebouwde Home Assistant-kaarten.

Dezelfde blokken staan als losse bestanden in `dashboard/kaarten/`, bijvoorbeeld [bediening.yaml](../dashboard/kaarten/bediening.yaml). In een zelfgeschreven YAML-dashboard plaats je een blok als lijstitem onder `cards:` van het gekozen tabblad of de gekozen sectie. [Kaarten](https://www.home-assistant.io/dashboards/cards/) · [Secties en slepen](https://www.home-assistant.io/dashboards/sections/) · [Masonry en kolommen](https://www.home-assistant.io/dashboards/masonry/)

## Accubediening

Naast **Accubediening** staat het pakketnummer van de geladen integratie, bijvoorbeeld **Pakket 0.6.24**. Controleer dit nummer na een update in HACS. De aanvullende bestanden voor planning en regeling werk je zelf bij. Controleer afzonderlijk of ze bij deze uitgave horen.

Onder **Technische informatie** vind je de versie van het pakket en van de ingebouwde accudriver. Geeft de gekoppelde entiteit geen herkenbare driverversie door, dan staat er **Niet beschikbaar**.

**Automatisch** hervat de planning. **Ontladen** volgt de actuele huisvraag. **NOM** kan ook een gemeten overschot opslaan. **Rust** vraagt 0 W zolang de sturing actief is. **Laden** en **Verkopen** openen een venster met de actuele acculading, het tarief en je keuzes. Alleen een bevestigde opdracht kan starten. De extra knop **Reserve** opent de instellingen voor de minimale acculading, automatisch bijladen en de piekgrens.

```yaml
type: custom:vitapower-bediening
```

### Nul op de meter

| Wat wil je doen? | Kies | Bij afname | Bij overschot |
| --- | --- | --- | --- |
| Alleen de huisvraag aanvullen | **Ontladen** | De accu levert aan huis. | De accu laadt niet bij. |
| De meter in beide richtingen volgen | **NOM** | De accu levert aan huis. | De accu neemt het overschot op. |
| Weer op prijs en planning sturen | **Automatisch** | De regeling volgt EMHASS. | De regeling volgt EMHASS. |

Kies **NOM** bij **Accubediening**. Stop eerst een lopende tijdelijke opdracht. Zodra je NOM kiest, telt de actuele balans op de ingestelde meter of fase. De regeling laat de prijsplanning, verkoop en automatisch bijladen uit het net tijdelijk buiten beschouwing. De keuze blijft staan als EMHASS opnieuw rekent. Kies **Automatisch** om weer volgens het plan te werken. Na een herstart begint de regeling in **Automatisch**.

Ontlaadt de accu al stabiel voor het huis in **Automatisch** of **Ontladen**? Bij een directe overstap naar **NOM** kan de accu blijven leveren. Hiervoor moeten de eerdere opdracht, de bevestiging, de AC-meting en de netmeter overeenstemmen. De eerste opdracht in NOM mag het vermogen alleen behouden of verlagen.

Bij terugkeer uit **NOM** of **Ontladen** naar **Automatisch** met **Vooruit plannen** kan de regeling kort wachten op een nieuw plan. In de eerste 1,5 seconde kan ze bij een bevestigde huisontlading de nulopdracht overslaan. Ze verlengt de lopende opdracht daarbij niet. Alleen een nieuw geldig plan mag weer vermogen vragen.

Bij **Ontladen** mag de gemeten huisvraag tijdens dit wachten maximaal 25 W lager liggen dan de lopende opdracht. Zodra het nieuwe huisplan er is, kan de regeling het vermogen meteen verlagen. Bij te weinig ruimte of een ontbrekend plan op de volgende regelstap na het wachten geeft ze de sturing vrij. Bij **NOM** kan de regeling de eigen sturing maximaal vijf seconden op 0 W houden terwijl EMHASS rekent. Hiervoor moet het vorige plan op de tijd van de standwissel na nog geldig zijn.

Daalt de huisvraag tijdens **Ontladen** of **Automatisch** en meet de P1-meter minstens 100 W teruglevering, dan kan de regeling eerder afregelen. Daarvoor moeten de accu en de meter de stabiele situatie minstens 3,2 seconden bevestigen. Kleine veranderingen van de acculimieten boven het gevraagde vermogen hoeven deze controle niet te onderbreken. De regeling controleert de actuele grenzen bij elke opdracht.

Bij 800 W overschot vraagt NOM vanuit rust maximaal 770 W laden. De regeling laat 25 W ruimte en rondt af naar beneden in stappen van 10 W. Verbruikt het huis vervolgens 600 W meer dan je opwekt, dan gaat de opdracht eerst naar 0 W. Pas na bevestiging van die nulstand, gemeten rust en een nieuw P1-bericht kan de accu 600 W gaan leveren. Een nieuwe richting begint vanaf 50 W beschikbaar vermogen na aftrek van de eventuele marge.

Nul is het streefvermogen op de meter. Een kleine restafname of teruglevering is normaal. Als een apparaat inschakelt of een wolk voor de zon schuift, kan het netvermogen kort sterker afwijken. De P1-meter ziet ook andere opwek op dezelfde aansluiting. Hij kan de herkomst van het overschot niet vaststellen.

Je minimumreserve begrenst de afgifte. De bovengrens begrenst het laden. Bij een volle accu gaat extra opwek naar het net. Bij de reserve kan NOM nog wel laden met overschot. De eigen vermogensgrenzen, ingevulde Energy Life-grenzen, installatiegrenzen en accubeveiligingen blijven gelden. Heeft de laadpaal voorrang tijdens een sessie, dan wacht NOM. Bij wegvallende metingen kan de regeling de sturing om veiligheidsredenen vrijgeven.

### Een tijdelijke opdracht geven

1. Kies bij **Laden** een bron. Bij **Zon en net** begrens je het totale laadvermogen. Bij **Netstroom plus beschikbare zon** begrens je alleen het extra vermogen uit het net. Met **Alleen zonneoverschot** volgt het laadvermogen het gemeten overschot.
2. Bij **Verkopen** kun je het zonneoverschot laten teruglopen terwijl de accu rust. Voor verkoop uit de accu controleer je eerst je teruglevertarief en de [verkoopinstellingen](planner.md#vooruit-plannen-en-een-avondoverschot-verkopen). **Alleen accuoverschot** houdt rekening met de berekende avondvraag. **Vast naar het net** mikt op een netto terugleververmogen, ook als het huisverbruik verandert. **Maximaal naar het net** benut de beschikbare ruimte. Voor die laatste twee keuzes moet je per opdracht uitdrukkelijk accepteren dat ook een ongunstige verkoop en gebruik van de avondreserve mogelijk zijn. De ingestelde minimumlading en elektrische beveiligingen blijven gelden.
3. Kies een vermogen in watt (W) en één of meer eindvoorwaarden. Een hoeveelheid in kilowattuur (kWh) is de geladen energie aan de AC-zijde of de gemeten teruglevering op de P1-meter, inclusief aanwezige zonneproductie. Eindtijd volgt de tijdzone van Home Assistant. **Einde van dit kwartier** betekent de eerstvolgende kwartiergrens. De eerste bereikte grens stopt de opdracht, uiterlijk na 24 uur. Het apparaat rapporteert de acculading in stappen van 0,4 procentpunt. Controleer het getoonde doel voordat je start.
4. Controleer de instellingen. Druk op **Start nu** om te beginnen. **Sluiten** verstuurt niets. Bij een actieve opdracht staat er **Opdracht vervangen**. Als een blokkade geldt, lees je de reden in het venster. De voortgang toont onder meer het gemeten vermogen, de energie en een kosten- of opbrengstindicatie. De kostenschatting telt bij laden alleen het gemeten netaandeel mee. De verkoopindicatie gebruikt de netto teruglevering en het teruglevertarief. Ook de resterende tijd is een schatting. **Aanpassen** opent een vervangende opdracht waarvan tijd en hoeveelheid opnieuw beginnen. **Stoppen** hervat de automatische planning. Na een herstart wordt een tijdelijke opdracht niet opnieuw gestart.

Een nieuw automatisch plan verandert je handmatige keuze niet. De regeling controleert opnieuw of je opdracht nog geldig is. Als de beschikbare ruimte kleiner wordt, kan het vermogen afnemen. Het oorspronkelijke doel en de eindtijd blijven gelden. Bij een stop toont de kaart waar mogelijk welke voorwaarde wegviel.

Wil je kort bijladen? Kies **Laden**, **Zon en net**, 800 W en een haalbaar doel boven de huidige lading, bijvoorbeeld 60%. Wis het aantal minuten of vul een extra tijdslimiet in. Controleer de actuele acculading voor je begint.

### Het laaddoel kiezen

Kies bij **Laden** bijvoorbeeld **15,6%** en druk op **Start nu**. Home Assistant vraagt om te stoppen bij de eerste bruikbare meting op of boven 15,6%. De bediening regelt automatisch dat de omvormer waar mogelijk één meetstap extra ruimte krijgt, in dit voorbeeld tot 16%. Dat verkleint de kans dat de omvormer te vroeg stopt. Door meetvertraging of uitloop kan de eindstand hoger liggen dan je doel.

De kaart gebruikt dit standaard bij alle drie de handmatige laadbronnen. De omvormergrens blijft binnen de maximale acculading en 100%. Als de extra meetstap niet past, geldt het doel zelf als bovengrens. De automatische planning, het reserveherstel en verkoop blijven ongewijzigd.

De accu rapporteert in stappen van 0,4 procentpunt. Bij bijvoorbeeld 15% zijn 14,8% en 15,2% de naastliggende meetstappen. Kies altijd een bereikbaar doel boven de huidige lading. Een eerdere tijd- of energiegrens blijft voorgaan.

Na een doelstop volgt een controle van het nulpunt en de werkelijke accustand. De kaart wacht op minimaal 45 seconden gemeten rust, bevestigd 0 W en een stabiele accustand. Een meetgat of een opvolgende opdracht kan de uitslag onzeker maken. De controle start geen nieuwe laadbeurt.

Gebruik je de actie `vitapower_setup.opdracht`? Het dashboard stuurt voor de extra meetstap automatisch `stop_pct` als stopdoel en `target_pct` als omvormergrens mee. Bestaande eigen automatiseringen die alleen `target_pct` meesturen houden precies die bovengrens. Bij vervangen of stoppen kun je met `command_id` de actuele `id` uit de geregistreerde entiteit **VP bediening** controleren. Standaard heet die `sensor.vp_bediening`. Gebruik na hernoemen de actuele entiteits-ID in eigen automatiseringen.

### Hoeveelheid en sessietotaal

**100 Wh is 0,1 kWh.** Bij 800 W gedurende 15 minuten kun je bij constant vermogen 0,2 kWh laden. Bij een mogelijk te grote hoeveelheid vraagt de kaart om bevestiging. De kaart gebruikt ook de geschatte ruimte in de accu als de capaciteit bekend is. Energie op de AC-zijde en energie die de accu opslaat kunnen door verliezen verschillen. Bij verkoop telt ook de zonnestroom die het net op gaat mee. Een bevestiging wordt niet in de snelkeuze bewaard. Controleer het doel na een wijziging opnieuw.

**Aanpassen → Opdracht vervangen** houdt bij dezelfde richting het totaal van de sessie bij. De kaart laat dan de huidige opdracht én de hele sessie zien. Als je na 0,12 kWh de opdracht vervangt en nog 0,08 kWh laadt, is het totaal 0,20 kWh. De nieuwe energiegrens en tijdslimiet gelden voor de vervangende opdracht. Na afloop zie je het laatste resultaat met het sessietotaal. Een nieuwe losse opdracht, een andere richting of herstart begint een nieuwe telling.

Bij **Alleen met knop** kan het totaal na verkoop uit de accu nog maximaal 15 seconden oplopen terwijl de omvormer zijn vermogen afbouwt. De regeling gebruikt daarvoor de gemeten netto teruglevering en het AC-vermogen van de omvormer. Er wordt geen extra verkoop gestart. Zodra een nieuwe opdracht begint, stopt deze meting. Bij ontbrekende metingen kan het totaal onvolledig zijn.

Voor een interval dat over de kwartiergrens loopt, verdeelt VitaPower het netaandeel naar de meettijden. Een tarief uit een nieuw geldig plan van dezelfde bron kan binnen de eerste 60 seconden van dat kwartier de ontbrekende kosten of opbrengst aanvullen. Een onbetrouwbare prijs blijft onbekend. De kWh-meting gaat door.

### Als het vermogen tijdelijk terugvalt

De kaart toont apart wat er is bevestigd en wat de omvormer doet. Na werkelijk laden herkent de kaart een terugval tot tussen −45 en +45 W bij een nog bevestigde laadopdracht. De schaduwberekening toont bij het naderen van de omvormergrens een mogelijk lager vermogen. Ze verandert de laadopdracht niet. Een daling rond het doel kan van de omvormer zelf komen. De automatische planning bepaalt tijdens de tijdelijke laadopdracht niet het laadvermogen. De bestaande elektrische grenzen en beveiligingen blijven gelden.

Bij een normale stop kan VitaPower NL maximaal vijf seconden actief 0 W vragen terwijl een geldig nieuw automatisch plan wordt berekend. De regelstatus kan daarbij `nul_na_opdracht` melden. Dit vereist een nog actieve eigen opdracht en een geldig plan van het huidige kwartier waarvan alleen de moduswissel nieuwer is. Bij een fout of verlopen plan blijft de veiligheidsstop gelden.

### Persoonlijke snelkeuzes

Geef een ingevulde opdracht bij **Bewaar als persoonlijke snelkeuze** een naam en kies **Bewaren**. Je kunt per Home Assistant-gebruiker maximaal twaalf eigen keuzes in deze browser opslaan. Dezelfde naam vervangt een eerdere keuze. Onder **Snelkeuzes** open je een instelling ter controle. Een financiële bevestiging wordt nooit bewaard. Gebruik **Verwijder** om een persoonlijke keuze te wissen.

### Onverwachte huispieken

Bij **Automatisch** met **Vooruit plannen** kan de accu tijdens geplande rust bijspringen als het huis plotseling meer vraagt. Op de bedieningskaart zie je of de acculading dit toelaat. De sensor **VP huispiek** kan een piek melden terwijl de accu in rust blijft. De kaart geeft aan waarom.

De grens staat bij installatie en bij de eerste update naar 0.6.8 op 20%. Als beheerder wijzig je die grens onder **Accubediening → Reserve → Piekgrens (%)** of via de installatiehulp. Kies een geheel percentage van 10 tot en met 95. De hervatting ligt steeds één procentpunt hoger. Kies je bijvoorbeeld 25%, dan stopt de piekopvang bij 25% en kan ze weer starten vanaf 26%.

- Op of onder de grens stopt de extra ontlading voor een onverwachte piek. Zodra de lading weer minstens één procentpunt hoger ligt, mag de regeling opnieuw bijspringen.
- Tussen beide waarden blijft de vorige beslissing gelden. Na een herstart of een onbruikbare meting wacht de regeling op een verse meting die de hervatting toelaat. De accu rapporteert in stappen van 0,4 procentpunt. De eerste gemelde stand vanaf 21% kan daardoor 21,2% zijn.
- De grens geldt ook als automatisch aanvullen uit staat. De gewone reserve, apparaatgrens en andere controles blijven gelden. Een hogere ondergrens gaat voor. De piekgrens zelf start geen laadbeurt.
- Tijdens een gepland ontlaadkwartier kan de accu de actuele huisvraag volgen, ook als het verbruik plots stijgt. Hiervoor blijft de gewone reserve gelden. Een aparte verkoopopdracht behoudt haar eigen voorwaarden.

### Automatisch aanvullen

De minimale lading is een grens voor ontladen en verkopen. Het werkelijk gemelde percentage kan verder dalen. De effectieve grens is de hoogste van de apparaatgrens, 10%, het modelminimum en je ingestelde reserve. De installatiehulp bewaart de reserve afzonderlijk van de apparaatinstellingen. Een beheerder kan deze instelling ook via de kaart wijzigen.

Bijvoorbeeld bij 15% reserve, 1 procentpunt marge en 30 seconden wachttijd begint aanvullen bij een aanhoudende meting van 14% of lager. Bij de apparaatgrens of 10%, afhankelijk van welke hoger is, vervalt de wachttijd. Herstel vraagt maximaal het gekozen vermogen, standaard 800 W. Een normale geplande laadbeurt mag meer vragen. Eenmaal begonnen vult de regeling aan tot de reserve is bereikt. Door de resolutie van de accuteller kan dat bijvoorbeeld 15,2% worden. Een overschot of geplande lading mag verder laden.

De omvormer kan zelf één meetstap eerder stoppen. Vanaf 0.6.7 beëindigt de regeling de resterende aanvraag ook als de meting binnen 0,4 procentpunt onder het doel blijft en bij een bevestigde laadopdracht tien seconden verse AC-metingen geen laadvermogen meer laten zien. Bij een doel van 15% kan dit bijvoorbeeld 14,8% zijn. Bij herstel moet de lading daarbij boven de harde ondergrens blijven. De ingestelde reserve verandert niet.

De regeling kan wachten op een goedkopere geplande lading van minstens 100 W binnen de gekozen termijn. De standaardtermijn is 60 minuten. Kies 0 minuten om het uitstel uit te schakelen. Na vijf minuten recente waarnemingen geldt de normale prognose. De berekening gebruikt de snelste daling over 1, 5, 15 en 60 minuten, minimaal 1 procentpunt per uur. Voor de korte meting valt één meetstap van 0,4 procentpunt binnen de marge. Tot twee minuten na de geplande start moet de voorspelde lading meer dan één procentpunt boven de harde ondergrens blijven. Het resultaat is een schatting. Het bestaande uitstel kan bij een normale kwartierwissel maximaal een minuut overbruggen. Een verschoven plan kan de oorspronkelijke deadline niet verlengen.

**Direct na een herstart** kan de status *Wacht op goedkopere laadbeurt na herstart* verschijnen. Tijdens de eerste vijf minuten meetgeschiedenis kan wachten al bij minimaal 30 seconden verse rustmetingen met een geldige P1, bevestigde 0 W, gemeten AC-vermogen tussen −45 en +45 W en een niet-dalende accustand. Een daling of onderbreking sluit deze eerste kans op uitstel. De ingestelde wachttijd wordt hiervoor niet verlengd. De prognose rekent gedurende deze fase met 2 procentpunten daling per uur tot twee minuten na de geplande start en vereist meer dan 1,4 procentpunt boven de harde grens. Bij een harde grens van 10% en een stabiele 12,8% kan een goedkopere geplande lading over 22 minuten zo in aanmerking komen. Een lading over 52 minuten ligt te ver weg. Een eerdere uiterste tijd blijft ook na een herstart een bovengrens.

Bij ontbrekende veiligheidsgegevens, een uitgeschakelde regeling of storingen krijgt bijladen geen voorrang op de beveiligingen. De uitgestelde laadtijd en de reden zijn te vinden in `sensor.vp_bediening`. De instelling wijzigt de ontlaadgrens van de fabrikant niet.

## Reserve en automatisch bijladen

Bij een minimum van 15% en een marge van 1 procentpunt komt aanvullen in beeld vanaf 14%. De ingestelde wachttijd voorkomt reageren op een korte daling. Bij een lage accustand krijgt herstel voorrang. De regeling kan wachten op een goedkopere geplande laadbeurt zolang de gemeten daling en de beschikbare marge dat toelaten. Kies bij maximaal uitstel 0 minuten om dit wachten uit te zetten. De strengere ondergrens van het apparaat blijft gelden. Instellingen voor de reserve gelden voor de installatie en worden gedeeld door alle gebruikers.

De kaart *Prijsbron en regeling* toont de status van de externe sturing en de P1-meting. Bij een vrijgegeven omvormer is een ruwe teruglezing van 0 W geen actieve opdracht. Controleer het gemeten accuvermogen voor de werkelijke energiestroom.

## Installatiecontrole

Bij een nieuwe installatie is dit een handige eerste kaart. Ze toont de uitkomst van de installatiehulp en de eerstvolgende stap, bijvoorbeeld een ontbrekende integratie koppelen.

```yaml
type: markdown
title: Installatiecontrole
entity_id: sensor.vp_installatiestatus
content: |-
  {% set sensor = 'sensor.vp_installatiestatus' %}
  {% if has_value(sensor) %}
  **{{ states(sensor) | capitalize }}**  
  {{ state_attr(sensor, 'summary') or '' }}

  {{ state_attr(sensor, 'next_step') or '' }}
  {% if state_attr(sensor, 'next_url') %}
  [Verder met {{ state_attr(sensor, 'next_title') }}]({{ state_attr(sensor, 'next_url') }})
  {% endif %}
  {% else %}
  Open **Instellingen → Apparaten & diensten** en voeg de VitaPower-installatiehulp toe of controleer de bestaande koppeling.
  {% endif %}
```

## Vier meters

Je ziet netvermogen, accuvermogen en acculading. Kies in de meterstap van de installatiehulp optioneel je gemeten zonneproductie in W of kW voor de vierde meter. Zonder beschikbare PV-meting toont die plek de gemeten stroom op de accufase. De gekleurde schalen dienen voor aflezen. De fysieke regeling gebruikt de bevestigde installatiegrenzen.

De accu toont zijn lading in procenten. Bij netvermogen betekent positief afname en bij het gemeten AC-vermogen van de accu betekent positief ontladen. De voorbeeldschalen kun je voor je eigen aansluiting aanpassen.

```yaml
type: grid
columns: 2
square: false
cards:
  - type: gauge
    name: Netvermogen (+ afname)
    entity: sensor.vp_grid_power
    min: -6000
    max: 6000
    needle: true
    segments:
      - {from: -6000, color: '#43a878'}
      - {from: 0, color: '#e4aa39'}
      - {from: 500, color: '#d95453'}
  - type: vertical-stack
    cards:
      - type: conditional
        conditions:
          - condition: state
            entity: sensor.vp_solar_power
            state_not: [unknown, unavailable]
        card:
          type: gauge
          name: Zonnevermogen
          entity: sensor.vp_solar_power
          min: 0
          max: 6000
          needle: true
          segments:
            - {from: 0, color: '#d95453'}
            - {from: 100, color: '#e4aa39'}
            - {from: 350, color: '#43a878'}
      - type: conditional
        conditions:
          - condition: state
            entity: sensor.vp_solar_power
            state: [unknown, unavailable]
        card:
          type: gauge
          name: Stroom op accufase
          entity: sensor.vp_grid_current
          min: 0
          max: 63
          needle: true
  - type: gauge
    name: Accuvermogen (+ ontladen)
    entity: sensor.vp_battery_power
    min: -3680
    max: 3680
    needle: true
    segments:
      - {from: -3680, color: '#568bd2'}
      - {from: 0, color: '#28a69a'}
  - type: gauge
    name: Acculading
    entity: sensor.vp_soc
    min: 0
    max: 100
    needle: true
    segments:
      - {from: 0, color: '#d95453'}
      - {from: 15, color: '#e4aa39'}
      - {from: 35, color: '#43a878'}
```

## Dagtellers

De ingebouwde VitaPower NL-driver levert de dagtellers van de gekoppelde accu. De kaart zoekt de entiteiten via de installatiehulp, ook bij een hernoemde accu. Tijdens de eerste installatiedag telt de driver vanaf het moment van toevoegen. Daarna begint hij om lokale middernacht een nieuwe dag. De meting aan de AC-zijde telt zowel netstroom als zonnestroom en omvat omzettingsverliezen. Voor een eurobedrag heb je ook de netimport per tariefperiode nodig.

```yaml
type: markdown
title: Accu vandaag
content: |-
  {% set meters = state_attr('sensor.vp_installatiestatus', 'daily_energy') or {} %}
  {% for key, label in [('charged_ac','Geladen (AC)'), ('discharged','Ontladen')] %}
  {% set id = meters.get(key) if meters is mapping else none %}
  {% if id is string and is_number(states(id)) and state_attr(id, 'unit_of_measurement') == 'kWh' %}
  **{{ label }}** · {{ ('%.2f' | format(states(id) | float)) | replace('.', ',') }} kWh
  {% else %}
  **{{ label }}** · geen meting
  {% endif %}

  {% endfor %}
```

## Prijsbron en actieve stand

Kies het merk op je contract of **Overige leverancier**. Hier zie je ook de gekozen accustand, toestemming voor fysieke sturing en het verschil tussen gevraagd en bevestigd vermogen. De hoofdschakelaar staat als alleen-lezen status op deze kaart. Voor de eerste inschakeling staan de stappen in de [hardwarehandleiding](hardware.md). [Prijsbron koppelen](prijzen.md)

### Energy Life

Open **Thuisaccu → Prijsbron en regeling → Energy Life**. Neem de maximale vermogens uit de app over in hele watt. Geef alleen de richting op die je wilt meenemen. Je kunt dit op elk moment wijzigen.

| Veld | Betekenis | Voorbeeld |
|---|---|---|
| Laden | Maximaal laadvermogen voor de planning | 3200 W |
| Ontladen | Maximaal ontlaadvermogen voor de planning | 3680 W |

**0 betekent geen opgave.** Met 0 schakel je laden of ontladen dus niet uit. Beide velden staan bij de eerste start op 0. Home Assistant bewaart je invoer bij een herstart. De koppeling leest deze instellingen niet uit Energy Life en schrijft niets terug naar de app. Pas je de app aan, werk dan desgewenst deze velden bij.

De planner rekent na een wijziging opnieuw. Hij kiest per richting de laagste toepasselijke grens van het rekenmodel, het installatieprofiel, de actieve lokale limieten en de opgegeven appwaarde. Staat je model voor ontladen op 2.500 W en voer je 3.680 W in, dan blijft het plan op maximaal 2.500 W. Je fysieke bediening en beveiligingen behouden hun eigen instellingen.

Controleer het resultaat bij de kenmerken van `sensor.vp_plan`. De waarden `planned_charge_limit_w` en `planned_discharge_limit_w` geven de maxima van het berekende plan in watt aan. Wat de accu op dit moment doet, zie je bij **Accuvermogen**.

Heb je een eigen dashboard? Zoek bij het toevoegen van entiteiten naar **VP Energy Life** of gebruik `input_number.vp_app_charge_limit_w` en `input_number.vp_app_discharge_limit_w`. De velden horen bij de installatie met planner. Het dashboard voor alleen meekijken blijft ongewijzigd.

### Kaart voor prijsbron en regeling

```yaml
type: entities
title: Prijsbron en regeling
show_header_toggle: false
entities:
  - type: simple-entity
    entity: input_select.vp_mode
    name: Gekozen accustand
    tap_action: {action: none}
    hold_action: {action: none}
    double_tap_action: {action: none}
  - entity: input_select.vp_strategy
    name: Planningsstrategie
  - entity: input_select.vp_netverkoop
    name: Netverkoop met bevestigd accutarief
  - entity: input_button.vp_koken_klaar
    name: Koken klaar voor vandaag
  - type: conditional
    conditions:
      - condition: state
        entity: input_text.vp_kookstatus
        state: unknown
    row:
      type: button
      entity: input_text.vp_kookstatus
      name: Kooksensor nog niet ingesteld
      icon: mdi:stove
      action_name: Instellen
      tap_action: {action: more-info}
  - type: conditional
    conditions:
      - condition: state
        entity: input_text.vp_kookstatus
        state: ''
    row:
      type: button
      entity: input_text.vp_kookstatus
      name: Geen kooksensor gekoppeld
      icon: mdi:stove
      action_name: Instellen
      tap_action: {action: more-info}
  - type: conditional
    conditions:
      - condition: state
        entity: input_text.vp_kookstatus
        state: unavailable
    row:
      type: section
      label: Kooksensorinstelling tijdelijk niet beschikbaar
  - type: conditional
    conditions:
      - condition: state
        entity: input_text.vp_kookstatus
        state_not: [unknown, unavailable, '']
    row:
      entity: input_text.vp_kookstatus
      name: Gekoppelde kooksensor (binary_sensor)
  - entity: input_number.vp_avondbuffer_kwh
    name: Extra reserve boven verwacht verbruik
  - entity: input_select.vp_price_source
    name: Energiemaatschappij / prijsbron
  - type: simple-entity
    entity: input_boolean.vp_control_enabled
    name: Fysieke accusturing ingeschakeld
    tap_action: {action: none}
    hold_action: {action: none}
    double_tap_action: {action: none}
  - type: conditional
    conditions:
      - condition: state
        entity: sensor.vp_control_advice
        state_not: [unknown, unavailable]
    row:
      entity: sensor.vp_control_advice
      name: Gevraagd vermogen (+ laden)
  - entity: sensor.vp_opdrachtstatus
    name: Externe sturing
  - entity: sensor.vp_confirmed_setpoint
    name: Teruggelezen waarde (ruw)
  - entity: sensor.vp_p1_status
    name: P1-meting
  - type: section
    label: Diagnose en hulp van AlphaESS
  - entity: input_boolean.vp_extra_diagnostiek
    name: Extra registers uitlezen
  - entity: sensor.vp_kalibratieoverdracht
    name: Overdracht
  - type: conditional
    conditions:
      - entity: input_boolean.vp_calibration_hold
        state: 'off'
    row:
      type: button
      name: Vrijhouden voor AlphaESS
      action_name: Vrijgeven
      tap_action:
        action: perform-action
        perform_action: input_boolean.turn_on
        target: {entity_id: input_boolean.vp_calibration_hold}
        confirmation:
          text: HA stopt de eigen sturing. De accu kan zelfstandig laden of ontladen. Dit start geen kalibratie. Doorgaan?
  - type: conditional
    conditions:
      - entity: input_boolean.vp_calibration_hold
        state: 'on'
    row:
      type: button
      name: AlphaESS is klaar
      action_name: Afronden
      tap_action:
        action: perform-action
        perform_action: script.vp_finish_calibration
        confirmation:
          text: Heeft AlphaESS de opdracht beëindigd? De fysieke sturing blijft uit tot je die zelf weer inschakelt.
  - type: section
    label: Energy Life · alleen voor planning
  - entity: input_number.vp_app_charge_limit_w
    name: Laden
  - entity: input_number.vp_app_discharge_limit_w
    name: Ontladen
  - type: section
    label: Handmatige invoer · 0 = niet ingevuld
```

## Planningsgrafiek

Installeer voor de volledige grafiek zelf **[Statistics Graph Chart Card van cataseven](https://github.com/cataseven/Statistics-Graph-Chart-Card)** via HACS. Is de kaart al geïnstalleerd? Controleer dan de versie in HACS en herlaad het dashboard. Het openen van het dashboard installeert niets. Zonder deze grafiekkaart blijven de kwartierprijzen, planning en schuifregelaar beschikbaar in de eenvoudige lokale weergave.

De grafiek toont de vloeiende prijslijn met kleurverloop en vlakvulling, de Nu-markering, gemeten acculading en verwachte acculading op de rechter schaal. Onder de grafiek staan aparte stroken voor het huishoudplan en verkoop. De titel noemt vandaag, morgen of beide dagen. Bij de actuele prijs staat €/kWh; voor Zonneplan vermeldt het bijschrift dat belastingen en btw inbegrepen zijn. De melding onder de grafiek geeft aan wanneer het geldige plan 100% verwacht, of dat het huidige plan geen 100% bereikt.

```yaml
type: custom:vitapower-plan-card
prices: sensor.vp_prices
plan: sensor.vp_plan
```

### Als de grafiek ontbreekt

De integratie registreert haar eigen module op `/vitapower_setup/static/vitapower-plan-card.js`. Je hoeft de kaart niet zelf te kopiëren of toe te voegen aan de dashboardbronnen. Bij een overstap van een oudere uitgave verwijder je zelf de oude verwijzing uit `frontend.extra_module_url` of uit je dashboardbronnen. Laat andere modules staan. [Overstappen](bijwerken.md)

Verschijnt *Custom element doesn't exist: vitapower-plan-card*? Controleer onder **Instellingen → Apparaten & diensten** of de VitaPower-integratie geladen is. Herlaad de pagina of de companion-app. Open bij aanhoudende problemen het modulepad op je eigen Home Assistant-adres. Bij een 404 controleer je de installatie via HACS en het logboek van Home Assistant.

### Wat betekenen de stroken?

De prijslijn toont de inkoopprijs. Het kleurverloop van groen via oranje naar rood volgt de prijsniveaus in €/kWh. De aparte stroken tonen de laad- en ontlaadplanning. **Groen** geeft gepland laden aan en **geel** gepland ontladen. De breedte is de tijdsduur. Tik op een kwartier of gebruik de schuifregelaar om de prijs, prijsband en het verwachte vermogen te zien. Het detail noemt ook kwartieren met 0 W en kwartieren waarvoor het plan nog ontbreekt. Ontbrekende prijzen onderbreken de lijn.

Met **Samen** zie je vandaag en morgen zodra de prijzen er zijn. Een lichtpaarse markering betekent **Verkoopkans**. Het tarief komt in aanmerking en de verwachte acculading aan het begin van dat kwartier ligt voldoende boven de berekende avondreserve. Elke kans gebruikt het huishoudplan als uitgangspunt. Meerdere kansen kun je daarom niet zonder herberekening bij elkaar optellen. Ook bij netverkoop uit kun je kansen bekijken. De volle paarse markering **Verkopen (vrijgegeven)** verschijnt uitsluitend in het huidige kwartier bij een door de regeling vrijgegeven en bevestigde ontlaadopdracht. Werkelijk netto teruggeleverd vermogen lees je op de netmeter. Bij de grafiek staat welke verkoopstand geldt en of je in proefbedrijf kijkt.

**Vandaag** en **Morgen** volgen de ingestelde tijdzone, inclusief de overgang tussen zomer- en wintertijd. Bij een verlopen plan of wijziging van leverancier wacht de kaart op een geldig plan. De stroken blijven de planning weergeven als je handmatig een stand kiest. Het werkelijke laad- of ontlaadvermogen lees je af op de accumeter. In de dure band kan het vermogen schommelen als de huisvraag verandert.

## Omvormerrendement en diagnose

VitaPower NL vergelijkt AC- en DC-energie tijdens 30 seconden stabiel laden of ontladen. Bekijk de richting en het meetmoment bij het laatste geldige resultaat. Het getal kan nog bij een eerder vermogen horen. Voor het energieverlies van een volledige cyclus gebruik je de afzonderlijke meting hieronder.

Bij de driver vind je ook informatie over de firmware, verschillen tussen celspanningen en het verloop van de uitlezing. De dagtellers kunnen ontbrekende beginstanden aanvullen uit bruikbare lokale historie. Controleer bij een afwijkende waarde eerst de beschikbaarheid van de metingen.

## AC-cyclusrendement

Hoeveel van de opgenomen energie levert de accu weer terug? Levert de accu 5,1 kWh en neemt hij binnen dezelfde cyclus 6,0 kWh op, dan is het gemeten AC-cyclusrendement 85%. Dit rekenvoorbeeld gaat over energie. De stroomprijs speelt geen rol.

1. Kies in de installatiehulp het AC-vermogen en de laadstatus van dezelfde lokale VitaPower. Gebruik de oorspronkelijke sensoren van de driver met hun gewone tekenrichting.
2. Zoek onder **Instellingen → Apparaten & diensten → Entiteiten** ook in de uitgeschakelde entiteiten. Schakel **AC-cyclusrendement** in bij **VitaPower metingen en advies**. De sensor verschijnt alleen als de installatiehulp de combinatie herkent.
3. Laat je normale planning draaien. De sensor begint bij de eerste ontlading nadat de accu 100% heeft bereikt. Hij telt opgenomen en geleverde energie apart op, inclusief tussentijds laden en gemeten verbruik tijdens de cyclus. Bij een stabiele terugkeer naar 100% berekent hij het percentage. Er zijn geen extra lees- of schrijfopdrachten aan de accu.

Voor een geldig resultaat moet de laadstatus tot 80% of lager zijn gedaald en moet de accu minstens 1 kWh hebben geleverd. Een plan dat nooit 100% haalt, levert geen volledige cyclus op. De sensor toont dan geen nieuwe uitslag. Je hoeft de laadgrenzen hiervoor niet te wijzigen.

De berekening gebruikt gemeten AC-vermogen en de verstreken tijd tussen de ontvangen metingen. Bij de snelle lokale driver verschijnt het accupercentage minder vaak dan het vermogen. Komt een nieuw percentage binnen terwijl de laatste AC-meting al verwerkt is, dan wacht de meter op een nieuw vermogensrapport. Hij telt geen energie dubbel.

**De meetstatus lezen**

- `waiting_full` betekent dat de sensor wacht tot de accu 100% bereikt zonder te ontladen. Bij `ready` kan de eerste ontlading de meting starten.
- `measuring` betekent dat de meting loopt. Bij `confirming_full` controleert de sensor of de lading na het bijladen stabiel op 100% blijft.
- Bij `source_unavailable` ontbreekt een bruikbaar meetpaar. Bekijk `last_gap` voor het laatste tijdstip en de reden. Een meetonderbreking hoeft geen storing van de accu te betekenen.

Bij de snelle driver geldt tijdens het meten en het bevestigen van 100% een maximum van drie seconden tussen AC-rapporten en acht seconden tussen rapporten van het accupercentage. Bij een meetgat vervalt de lopende poging. De laatste volledige uitslag blijft voor hetzelfde apparaat beschikbaar. Als er nog geen volledig resultaat is, kan de waarde onbekend zijn.

**Vóór de eerste ontlading** kan de cyclusmeter sinds 0.6.12 in de stand `ready` maximaal vier seconden tussen twee snelle AC-rapporten accepteren. Daarvoor moet de accustand gelijk blijven op minstens 99%. Beide vermogens moeten tussen −45 en 0 W liggen en mogen hoogstens 10 W verschillen. Alle andere meetcontroles blijven gelden. Zo hoeft de meter na een kleine vertraging bij bijvoorbeeld 99,6% niet opnieuw op 100% te wachten.

Ziet de controleklok de vertraging al vóór het nieuwe rapport, dan vermeldt `pending_idle_gap_since` het tijdstip van de laatste meting. Na een geaccepteerd interval van meer dan drie seconden toont `last_idle_gap` de duur, beide vermogens, het accupercentage en het tijdstip van herstel. De meter telt over dit interval geen energie mee. Bij een te late meting of een verandering buiten deze voorwaarden vervalt de uitzondering.

Bij een korte herlaadactie binnen dezelfde Home Assistant-sessie mag de meter alleen door als beide oorspronkelijke rapporten nog identiek en vers zijn. Na een herstart van Home Assistant is die continuïteit niet aangetoond. Als de vorige meting is opgeslagen, toont `interrupted_cycle` het gemeten deel en de reden van afbreken. Dit deel telt niet als voltooide cyclus.

### Vergelijken met een onafhankelijke energiemeter

Een afzonderlijke bidirectionele kWh-meter op de accugroep kan de meting aan de AC-zijde onafhankelijk vergelijken. Een MID-gecertificeerde meter is hiervoor een mogelijke referentie. Dit is geen P1-meter en neemt de accusturing niet over. Je hebt zo'n extra meter niet nodig voor de normale integratie. De bestaande cyclusmeter gebruikt de lokale AC-sensor; een onafhankelijke vergelijking wordt niet automatisch uitgevoerd.

Houd AC-opname, AC-afgifte, interne DC-lading en DC-ontlading afzonderlijk. Vergelijk alleen dezelfde tijdsperiode, juiste richting en meeteenheid, zonder tellerreset of meetgat. Voor een volledig cyclusrendement moeten de begin- en eindtoestand van de accu vergelijkbaar zijn en moet de volledige cyclus zijn gemeten. Bij afgeronde waarden is de uitkomst indicatief. Een gemeten opname van 7,83 kWh AC en afgifte van 6,3 kWh AC geeft bijvoorbeeld ongeveer 80,5% als energieratio. Zonder bevestigde cyclusgrenzen is dat geen gevalideerd cyclusrendement. De verhouding tussen AC-afgifte en DC-ontlading is een ander getal.

Trek een gemeten vermogen in rust niet vermenigvuldigd met de hele laad- en ontlaadtijd af. Het rustvermogen kan tijdens actieve omzetting anders zijn. Meet rustenergie over werkelijk vastgestelde rustintervallen afzonderlijk; bij het bruto AC-cyclusrendement blijft alle werkelijk gemeten opname binnen de cyclus inbegrepen.

Energieopname na de eerste melding van 100% is niet automatisch extra bruikbare capaciteit. Houd die AC-opname en eventuele DC-lading apart. Pas met een vergelijkbare vervolgontlading, gelijke begin-/eindtoestand en betrouwbare metingen kun je onderzoeken of er extra bruikbare energie beschikbaar was. Verander de laadgrenzen niet voor deze vergelijking.

## Extra diagnose en kalibratie

In **Prijsbron en regeling** kun je extra registers laten uitlezen. De afzonderlijke sensoren staan bij het apparaat. **Vrijhouden voor AlphaESS** schakelt de fysieke regeling uit en geeft een eigen opdracht terug. Gebruik dit alleen na overleg met AlphaESS. Wacht op **Vrij voor AlphaESS**. Na bevestiging van AlphaESS kun je afronden zodra de omvormer weer vrij is. De fysieke regeling blijft uit tot je die zelf inschakelt. Een nieuwe waarde van het kalibratieregister verandert hier niets aan.

[Toelichting bij de metingen](driver.md#extra-registers)

Bij een nieuw plan blijft je handmatige keuze leidend zolang de actuele grenzen dat toelaten. De kaart toont waar mogelijk de reden van een stop. Met **Alleen met knop** kan de geschatte opbrengst ook de gemeten afbouw van een accuverkoop bevatten, tot maximaal 15 seconden na afloop. De opdracht eindigt op tijd.

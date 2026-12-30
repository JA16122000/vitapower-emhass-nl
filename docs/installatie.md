# Je VitaPower toevoegen aan Home Assistant

Gebruik je al een VitaPower-integratie? Lees eerst [Bijwerken](bijwerken.md). Begin bij een nieuwe installatie met uitlezen. Je hebt een beheerdersaccount en Home Assistant Core 2026.11.3 of hoger nodig. Kijk bij [Wat heb je nodig?](vereisten.md) welke onderdelen je voor jouw doel gebruikt.

## Kies hoe je updates ontvangt

HACS verzorgt de installatie en de updates van de integratie. Je kiest zelf het moment. De installatiehulp installeert geen andere integraties of dashboardkaarten en start Home Assistant niet opnieuw.

## Laat de energiezuinige modus uit

> **Gebruik je de back-upuitgang voor apparaten die moeten blijven werken? Zet de energiezuinige modus uit.** In de spaarstand pauzeren zowel de AC-uitgang als de back-upuitgang. Apparaten die daarvan afhankelijk zijn, verliezen dan hun voeding.

Ook voor automatische sturing adviseren we uit voorzorg **Uit**. Volgens AlphaESS staat de functie af fabriek aan. Bij netverbinding kan de accu na 30 minuten zonder belasting en zonder laad- of ontlaadvraag in de spaarstand gaan. AlphaESS vermeldt dat wekken via de app of op afstand dan niet mogelijk is. Of een lokale Modbus-opdracht de accu kan wekken, is niet afzonderlijk bevestigd. Reken daar bij een gepland laadkwartier dus niet op.

1. Open in **Energy Life** de apparaatgegevens van je VitaPower en kies **Master** of **Host**.
2. Ga naar **Instellingen → Energiezuinige modus**. AlphaESS noemt dit ook **Lage-energiemodus** of **Low Power Mode**. Zet de schakelaar uit en tik op **Opslaan**.
3. Controleer wanneer de accu online is of er **Uit** staat. Dit staat los van de bedrijfsmodus **Eigen gebruik**.

**Staat de accu al in de spaarstand?** Druk op de knop op de accu om die tijdelijk te wekken. Laat je de functie aan, dan kan de accu weer in de spaarstand gaan. Volgens AlphaESS verlaat de accu de spaarstand ook zodra hij de gewijzigde instelling **Uit** ontvangt.

[Handleiding van AlphaESS](https://docs.alphaess.com/nl/apps/energy-life/use-energy-life/device-control/low-power-mode.html) · [Wat weten we over lokale sturing?](energiezuinige-modus.md)

## 1. Open het project in de Marktplaats

1. Ga naar **Instellingen → Marktplaats** (HACS) en zoek **VitaPower met EMHASS (NL)**. Zie je het project nog niet? Open dan [VitaPower rechtstreeks in de Marktplaats](https://my.home-assistant.io/redirect/marketplace_repository/?owner=JA16122000&repository=vitapower-emhass-nl&category=integration).
2. Kies **Installeren**. Laat **Pre-release** uit voor de stabiele versie. Herstart Home Assistant zelf als daarom wordt gevraagd.
3. Ga naar **Instellingen → Apparaten & diensten → Integratie toevoegen** en zoek [VitaPower installatiehulp](https://my.home-assistant.io/redirect/config_flow_start/?domain=vitapower_setup). Bestaat de integratie al? Kies dan **⋮ → Opnieuw configureren**.

## 2. Kies wat je wilt gebruiken

### Alleen uitlezen zonder EMHASS

Verbind de VitaPower via de LAN-poort. Kies **Alleen uitlezen zonder EMHASS**, vul het lokale IPv4-adres in en bevestig dat de Modbus-verbinding vrij is. Controleer bij het gevonden apparaat het laadpercentage en het actuele AC-vermogen. **Wil je alleen uitlezen? Dan ben je klaar.** De driver is ingebouwd. Je hebt geen dashboardbestand, planner, P1-meter of toegangstoken nodig.

### Bestaande koppeling of volledige installatie

- Heb je al een koppeling? Kies **Zelf het statusdashboard toevoegen**. Plaats zelf het voorbeeldbestand `vitapower-monitor.yaml` uit de aanvullende ZIP en voeg het [dashboard](dashboard.md) toe. Laat je bestaande koppeling de accu uitlezen.
- Wil je plannen? Kies **Planning en lokale sturing voorbereiden** en volg stap 3. Voor de uitgebreide grafiek installeer je zelf [Statistics Graph Chart Card](https://github.com/cataseven/Statistics-Graph-Chart-Card) via HACS.

## 3. Koppel je eigen meters, tarieven en planner

1. Maak een back-up. Download bij [de uitgave van jouw versie](https://github.com/JA16122000/vitapower-emhass-nl/releases) het aanvullende bestand **Home-Assistant-installatie.zip**. Pak het eerst in een lege map uit.
2. Plaats de benodigde mappen `custom_templates`, `packages`, `planner`, `vitapower` en het gekozen dashboardbestand onder je Home Assistant-configuratiemap. Bewaar je bestaande instellingen. De ZIP bevat geen tweede integratie. De blauwdruk is optioneel.
3. Kies in de installatiehulp **Planning en lokale sturing voorbereiden**. Staan de pakketbestanden al op hun plek? Kies dan zo nodig **Handmatige installatie bekijken**. Voeg de getoonde regels zelf samen met je bestaande `configuration.yaml`. Gebruik elke hoofdsleutel en elk pakket één keer. Gebruik je al `packages: !include_dir_named packages`? Dan heb je alleen het dashboardgedeelte nodig. Controleer de configuratie en herstart zelf.
4. Gebruik een bestaande EMHASS-server of installeer EMHASS zelf. Op Home Assistant OS kan dat via **Apps**. Bij Home Assistant Container draai je EMHASS als aparte dienst. Maak bij een eerste installatie lokaal `planner/config.json` vanuit `planner/config.example.json`. Vul daar de adressen en [beide tokens](start.md#2-welke-api-of-sleutel-heb-ik-nodig) in. Zie [Onderdelen](onderdelen.md) en [Planner](planner.md).
5. Koppel de ingebouwde driver alleen met een vrije verbinding en uitgeschakelde sturing. Selecteer de juiste P1-, accu- en vermogenssensoren, leverancier, fase en grenzen. De installatiehulp toont welke regels je zelf moet aanpassen in je YAML- en JSON-bestanden. Controleer de configuratie en laad deze opnieuw. Bevestig de instellingen pas nadat de controle slaagt.

### Vergelijken met je bestaande accuregeling

Een bestaand systeem kan blijven meten zolang de nieuwe driver geen tweede verbinding opent. Gebruik voor een vergelijking de beschikbare meetwaarden. Laat de fysieke sturing van VitaPower uit.

## 4. Controleer een kwartier

Vergelijk de actuele tijd, tariefbron, spanning, stroom, netrichting en acculading met je eigen meters. Controleer de berekening en eventuele blokkades in de installatiestatus.

## 5. Fysieke accubediening afzonderlijk inrichten

Volg de [driverinstructies](driver.md) en [controle voor je aansluiting](hardware.md). Laat één regelaar de accu aansturen. Controleer eerst of je voor de accufase gelijktijdige, actuele metingen van nettovermogen, spanning en stroom hebt. Bij drie fasen vereist de regeling de originele kanalen van één HomeWizard P1 (HWE-P1). Op één fase kun je ook andere bronnen kiezen als ze aan de [meetvoorwaarden](compatibiliteit.md) voldoen. Fysieke sturing met [Tibber Pulse](tibber-pulse.md) is nog niet in de praktijk bevestigd.

## Als iets ontbreekt

| Wat je ziet | Wat je kunt controleren |
|---|---|
| Geen prijzen | Gekozen leverancier, lokale tijdzone, bronentiteit, attribuut en eenheid. Bekijk `sensor.vp_prices` en het attribuut `status`. |
| Prijzen aanwezig, geen plan | Bekijk `sensor.vp_plan` en `reason`. Controleer de volledige dagprijzen, de EMHASS-URL, de verbruiksgegevens en de ingestelde limieten. |
| Het plan is zichtbaar, de accu volgt nog niet | Controleer eerst of jouw installatieprofiel bevestigd is en fysieke bediening ondersteunt. Vergelijk daarna stand, hoofdschakelaar, SOC, actuele meettijden en apparaatgrenzen. Controleer de teruggelezen Modbus-opdracht. |
| De accu reageert na een periode van rust niet op het plan | Controleer in Energy Life of de accu in de spaarstand staat. Volg zo nodig de [stappen voor de energiezuinige modus](energiezuinige-modus.md). Controleer daarna de actuele metingen, het plan en de teruggelezen opdracht. |
| De meters bestaan maar geven geen waarde | Controleer de gekozen meter en eenheid in de installatiewizard. Zoek na eerdere proefinstallaties naar automatisch hernoemde entiteiten met het achtervoegsel `_2`. |
| De grafiekkaart ontbreekt | Controleer het pad van de JavaScript-module en ververs de browser. Zie [Dashboard installeren](dashboard.md). |

## Meet- en adviesentiteiten

Onder **VitaPower installatiehulp** staat het apparaat **VitaPower metingen en advies**. Het bevat negen sensoren. De aparte installatiestatus blijft onder de installatiehulp staan. Via **Opnieuw configureren → Metingen en virtueel advies** kies je de meetbronnen en virtuele grenzen voor jouw woning. Deze route leest bestaande sensoren en kan ook naast een andere accuregeling werken.

| Sensor | Betekenis |
|---|---|
| Gemeten AC-vermogen | Werkelijk accuvermogen in W. Positief is ontladen. |
| Laadpercentage en batterijgezondheid | Twee afzonderlijke percentages voor SOC en SOH. Kies voor SOH de gezondheidsmeting van dezelfde accu. |
| Geschat laadplafond en geschat ontlaadplafond | Twee schattingen in W uit de P1-metingen, de gekozen fasestroomgrens en virtuele vermogensgrenzen. De BMS-grenzen voor de fysieke regeling hebben hun eigen bronnen. |
| Gemeten lading na begrenzing | Het gemeten laadvermogen, begrensd op het virtuele laadplafond. |
| Toestand virtueel advies | Geeft onder meer aan of metingen ontbreken, het plan is verlopen of de schatting het plan begrenst. |
| Begrensd plan | Het actuele planvermogen na begrenzing. Positief is laden. Zonder actueel plan heeft deze sensor geen waarde. |
| Geschatte prijsband | Schat de prijsklasse per kalenderdag. Standaard telt de goedkoopste 30% als laag en de duurste 30% als hoog. Negatieve tarieven hebben een eigen klasse. Gelijke prijzen op een grens kunnen een onbekende band geven. Het attribuut `quarters` bevat de resterende bekende kwartieren. |

Zonder eigen bronkeuze volgen de sensoren de pakketmetingen, de geselecteerde kwartierprijzen en het geldige kwartier uit **VP plan**. Een externe planbron in W of kW mag een andere planning volgen. Voor vergelijking met een bestaande installatie kies je aan beide kanten dezelfde bronnen, tekens, vermogensgrenzen, maximale meetleeftijd en prijspercentages. De fysieke planner gebruikt zijn eigen prijsbanden. De nieuwe entiteiten krijgen eigen ID's en kunnen naast bestaande Local-sensoren staan.

## Historie bij een snelle P1-meter

De genormaliseerde meetentiteiten publiceren ook de tijd van de laatste bronmelding. Als je de historie al op de oorspronkelijke sensoren opslaat, kun je deze duplicaten uitsluiten in je bestaande Recorder-configuratie. Houd de huismeter die je aan de planner koppelt in Recorder. [Recorder-filters](https://www.home-assistant.io/integrations/recorder/#configure-filter)

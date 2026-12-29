# Je VitaPower toevoegen aan Home Assistant

Gebruik je al een VitaPower-integratie? Lees eerst [Bijwerken](bijwerken.md). Begin bij een nieuwe installatie met uitlezen. Activeer de regeling pas nadat je de meetwaarden, limieten en de aansluiting hebt gecontroleerd.

## Kies hoe je updates ontvangt

HACS verzorgt de installatie en de updates van de integratie. Je kiest zelf het moment. De installatiehulp installeert geen andere integraties of dashboardkaarten en start Home Assistant niet opnieuw.

## Laat de energiezuinige modus uit

> **Laat je Home Assistant de VitaPower aansturen? Houd dan in Energy Life de optie Energiezuinige modus op Uit.** Controleer dit ook bij een nieuwe accu. Volgens AlphaESS staat deze optie af fabriek aan.

1. Open in **Energy Life** de apparaatgegevens van je VitaPower en kies **Master**.
2. Ga naar **Instellingen → Energiezuinige modus**. Zet de schakelaar uit en tik op **Opslaan** als je de instelling wijzigt.
3. Controleer in het overzicht of er **Uit** staat. Dit is een aparte instelling naast de bedrijfsmodus **Eigen gebruik**.

**Waarom is dit belangrijk?** Als de functie aanstaat en er 30 minuten geen belasting en geen laad- of ontlaadvraag is, kan de VitaPower in de spaarstand gaan. Dan pauzeren de AC- en back-upuitgangen. Apparaten die van deze uitgangen afhankelijk zijn, krijgen dan geen stroom.

Een geplande opdracht van Home Assistant kan de accu niet op afstand wekken. Daardoor kan de accu bijvoorbeeld na een rustige nacht een goedkoop laadkwartier missen, ook als EMHASS een geldig plan heeft gemaakt.

**Staat de accu al in de spaarstand?** Schakel de functie in Energy Life uit en sla de wijziging op. Daarmee verlaat de accu de spaarstand. Met de knop op het apparaat kun je de accu ook tijdelijk wekken, maar als de functie aan blijft, kan de accu opnieuw in de spaarstand gaan.

[Uitleg van AlphaESS over de energiezuinige modus (Low Power Mode)](https://docs.alphaess.com/apps/energy-life/use-energy-life/device-control/low-power-mode.html)

## 1. Open het project in de Marktplaats

Open [VitaPower in HACS](https://my.home-assistant.io/redirect/marketplace_repository/?owner=JA16122000&repository=vitapower-emhass-nl&category=integration). Voeg de repository zo nodig zelf toe als integratie. Installeer de versie die je wilt gebruiken. Voer een vereiste herstart zelf uit. Open daarna [VitaPower installatiehulp](https://my.home-assistant.io/redirect/config_flow_start/?domain=vitapower_setup).

## 2. Kies wat je wilt gebruiken

### Alleen uitlezen zonder EMHASS

Kies **Alleen uitlezen**, vul het lokale IPv4-adres van de VitaPower in en bevestig dat de Modbus-verbinding vrij is. Controleer het gevonden apparaat en de metingen. Voor deze route heb je geen dashboardbestand, planner, P1-meter of toegangstoken nodig.

### Bestaande koppeling of volledige installatie

Voor een statusdashboard plaats je zelf alleen het voorbeeldbestand `vitapower-monitor.yaml` en voeg je het dashboard toe. Voor het volledige dashboard met de uitgebreide grafiek installeer je zelf [Statistics Graph Chart Card](https://github.com/cataseven/Statistics-Graph-Chart-Card) via HACS.

## 3. Koppel je eigen meters, tarieven en planner

1. Maak een back-up. Download bij [de uitgave van jouw versie](https://github.com/JA16122000/vitapower-emhass-nl/releases) het aanvullende bestand **Home-Assistant-installatie.zip**. Pak het eerst in een lege map uit.
2. Plaats de benodigde mappen `custom_templates`, `packages`, `planner`, `vitapower` en het gekozen dashboardbestand onder je Home Assistant-configuratiemap. Bewaar je bestaande instellingen. De ZIP bevat geen tweede integratie. De blauwdruk is optioneel.
3. Kies in de installatiehulp **Planning en lokale sturing voorbereiden**. Voeg de getoonde regels zelf samen met je bestaande `configuration.yaml`. Gebruik elke hoofdsleutel en elk pakket één keer. Gebruik je al `packages: !include_dir_named packages`? Dan heb je alleen het dashboardgedeelte nodig. Controleer de configuratie en herstart zelf.
4. Installeer EMHASS afzonderlijk. Maak bij een eerste installatie lokaal `planner/config.json` vanuit `planner/config.example.json`. Neem de juiste adressen en tokens op. Bewaar deze uitsluitend lokaal. Zie [Onderdelen](onderdelen.md) en [Planner](planner.md).
5. Koppel de ingebouwde driver alleen met een vrije verbinding en uitgeschakelde sturing. Selecteer de juiste P1-, accu- en vermogenssensoren, leverancier, fase en grenzen. De installatiehulp toont welke regels je zelf moet aanpassen in je YAML- en JSON-bestanden. Controleer de configuratie en laad deze opnieuw. Bevestig de instellingen pas nadat de controle slaagt.

### Vergelijken met je bestaande accuregeling

Een bestaand systeem kan blijven meten zolang de nieuwe driver geen tweede verbinding opent. Gebruik voor een vergelijking de beschikbare meetwaarden. Laat de fysieke sturing van VitaPower uit.

## 4. Controleer een kwartier

Vergelijk de actuele tijd, tariefbron, spanning, stroom, netrichting en acculading met je eigen meters. Controleer de berekening en eventuele blokkades in de installatiestatus.

## 5. Fysieke accubediening afzonderlijk inrichten

Volg de [driverinstructies](driver.md) en [controle voor je aansluiting](hardware.md). De aanwezigheid van een plan geeft op zichzelf geen toestemming voor accusturing.

## Als iets ontbreekt

| Wat je ziet | Wat je kunt controleren |
|---|---|
| Geen prijzen | Gekozen leverancier, lokale tijdzone, bronentiteit, attribuut en eenheid. Bekijk `sensor.vp_prices` en het attribuut `status`. |
| Prijzen aanwezig, geen plan | Bekijk `sensor.vp_plan` en `reason`. Controleer de volledige dagprijzen, de EMHASS-URL, de verbruiksgegevens en de ingestelde limieten. |
| Het plan is zichtbaar, de accu volgt nog niet | Controleer eerst of jouw installatieprofiel bevestigd is en fysieke bediening ondersteunt. Vergelijk daarna stand, hoofdschakelaar, SOC, actuele meettijden en apparaatgrenzen. Controleer de teruggelezen Modbus-opdracht. |
| De accu reageert na een periode van rust niet op het plan | Controleer in Energy Life bij **Master → Instellingen** of **Energiezuinige modus** op **Uit** staat. Sla een wijziging op en controleer daarna de actuele metingen en het plan. |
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

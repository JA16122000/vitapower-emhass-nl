# Je VitaPower toevoegen aan Home Assistant

Heb je alleen de accu en nog geen Home Assistant? [Start hier vanaf nul](start.md).

Begin als beheerder van je eigen Home Assistant. Voor deze uitgave heb je Core **2026.11.3 of hoger** nodig. Je vindt je versie onder **Instellingen → Systeem → Over**. Je installeert de VitaPower-installatiehulp via de ingebouwde **Marktplaats**. Gebruik je al een oudere VitaPower-installatie, lees dan eerst [Bijwerken](bijwerken.md).

## Kies hoe je updates ontvangt

De installatiehulp zet **automatisch bijwerken** voor nieuwe installaties standaard aan. Alleen stabiele updates worden automatisch geïnstalleerd. Een update kan Home Assistant herstarten. Je kunt de schakelaar meteen uitzetten en later zelf een update starten.

Kies bij **Wil je bètaversies ontvangen?** voor **Ja** of **Nee**. Bij **Ja** zie je ook beschikbare testversies. Voor de installatie van elke bèta moet je de versie apart bevestigen. De versiecontrole loopt elke vijf minuten. [Instellingen en versienummers](bijwerken.md#versienummers-vanaf-2027)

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

1. Klik op **[Open VitaPower in mijn Marktplaats](https://my.home-assistant.io/redirect/marketplace_repository/?owner=JA16122000&repository=vitapower-emhass-nl&category=integration)**. Vul zo nodig het adres in dat je normaal gebruikt om jouw Home Assistant te openen.
2. Bevestig het toevoegen van de repository. Vraagt de Marktplaats om een GitHub-verbinding? Volg de aanmelding met je eigen GitHub-account en ga terug naar Home Assistant.
3. Kies op de projectpagina voor **Installeren**. Schakel **Pre-release** in als de gewenste bètaversie nog ontbreekt.
4. Open **[VitaPower installatiehulp](https://my.home-assistant.io/redirect/config_flow_start/?domain=vitapower_setup)**. Je kunt ook naar **Instellingen → Apparaten & diensten → Integratie toevoegen** gaan en **VitaPower installatiehulp** zoeken. Volg een herstartmelding van Home Assistant als die verschijnt.

Liever via de menu’s? Ga naar **Instellingen → Marktplaats → Toevoegen via link**, plak `https://github.com/JA16122000/vitapower-emhass-nl` en kies **Integratie**. De Marktplaats is ingebouwd vanaf Home Assistant 2026.11. [Officiële uitleg](https://www.home-assistant.io/integrations/marketplace/)

## 2. Kies wat je wilt gebruiken

| Keuze in de wizard | Wat krijg je? |
|---|---|
| **Alleen uitlezen zonder EMHASS** | Een nieuwe lokale koppeling en het statusdashboard. De VitaPower blijft zelf het laden en ontladen regelen. |
| **Meekijken met een statusdashboard** | De installatiecontrole en beschikbare metingen van je bestaande koppeling. Je kunt het dashboard ook alvast bekijken voordat je de accu hebt. |
| **Planning en lokale sturing voorbereiden** | De prijsadapters, de EMHASS-koppeling, de regelpakketten en het volledige dashboard voor één VitaPower 3600 AC op één bemeten netfase. |
| **Alleen de installatiecheck toevoegen** | Een sensor die aangeeft wat ontbreekt. Kies deze route als je de checklist wilt gebruiken in je bestaande inrichting. |

### Alleen uitlezen zonder EMHASS

Sluit de VitaPower via de LAN-poort aan op je thuisnetwerk. Zoek het lokale IP-adres van de accu op in je router. Je hebt geen P1-meter, prijsbron, toegangstokens of EMHASS nodig.

1. Kies **Alleen uitlezen zonder EMHASS** en vul het IP-adres van de accu in. De wizard gebruikt poort **502** en Modbus-unit **85**.
2. Controleer of de Modbus-verbinding vrij is en bevestig dit. De accu ondersteunt één Modbus TCP-client tegelijk. Gebruik je bijvoorbeeld evcc alleen voor je auto, dan kan dat gewoon. Maakt evcc rechtstreeks verbinding met de accu via Modbus, dan is die verbinding al bezet.
3. Rond de wizard af. De installatiehulp plaatst **VitaPower NL 0.6.19** en het statusdashboard. [Controleer de configuratie](https://my.home-assistant.io/redirect/tools_yaml/) onder **Hulpmiddelen → YAML**. Kies na een geslaagde controle onder **Instellingen → Systeem** via het aan/uit-symbool **Home Assistant opnieuw starten**.
4. Na de herstart probeert Home Assistant de accu automatisch te koppelen. Open **VitaPower** in de zijbalk. Zie je het laadpercentage en het accuvermogen? Dan ben je klaar.

**Lukt koppelen niet?** Controleer het IP-adres, de netwerkkabel en de vrije Modbus-verbinding. Open **Instellingen → Apparaten & diensten → VitaPower installatiehulp → ⋮ → Opnieuw configureren** en probeer het opnieuw.

**Later toch sturen?** De koppeling blijft alleen uitlezen, ook als je later de planning toevoegt. Voor fysieke bediening moet je de accu bewust opnieuw koppelen met sturing en de controles in stap 5 doorlopen.

### Bestaande koppeling of volledige installatie

Lees het bestandsoverzicht, bevestig de wijzigingen en rond de wizard af. Vraagt de hulp om een herstart, [controleer dan eerst de configuratie](https://my.home-assistant.io/redirect/tools_yaml/). Open na de herstart **VitaPower** in de zijbalk. Voor het statusdashboard ben je nu klaar. Volg voor de volledige installatie de volgende stappen.

## 3. Koppel je eigen meters, tarieven en planner

Bij drie fasen kan één VitaPower regelen op de bekende accufase met de drie bijbehorende HomeWizard P1-kanalen. Voor meekijken of een proefplan mag je ook het woningtotaal gebruiken. Wil je ook een voorbeeldplan zien, vink dan bij het installatieprofiel de optie voor simulatie aan. Kies het nettovermogen van de hele woning en de metingen van één gekozen VitaPower. De simulatie geeft een indicatie voor die accu. Ook bij meerdere hoofdunits blijft de fysieke bediening uit.

Open de installatiehulp opnieuw en kies **Mijn opstelling, meters en planner instellen** zodra de pakketbestanden zijn geplaatst. Bij **Hoe is je VitaPower aangesloten?** geef je de gegevens van je eigen installatie op. Bij de installatiecheck vind je hulp voor ontbrekende koppelingen. Voeg bijvoorbeeld de koppeling voor jouw P1-lezer of leverancier toe, doorloop de aanmelding en kom daarna terug in de wizard. Voor de planning is een werkende EMHASS-app op Home Assistant OS of een eigen bereikbare EMHASS-server nodig.

1. Selecteer je P1-sensoren voor het nettovermogen, de spanning en de stroom van dezelfde netfase. Koppel het laadpercentage en het werkelijke AC-vermogen van jouw accu. Bij netafname hoort het genormaliseerde netvermogen positief te zijn. Bij ontladen hoort het genormaliseerde accuvermogen positief te zijn.
2. Kies de leverancier en de **volledige reeks all-in inkoopprijzen** van jouw contract. Vergelijk een goedkoop en een duur kwartier met de leveranciersapp. Een tarief van 30 cent verschijnt als **€ 0,30/kWh**. [Prijsbron koppelen](prijzen.md)
3. Koppel een werkende EMHASS-server en vul de toegangstokens uitsluitend in je eigen Home Assistant in. Kies de bron voor je huishoudverbruik en je zonneprognose. Je kunt met een eigen verbruiksprofiel van 24 uur beginnen. Voor een woning zonder panelen kun je nulproductie kiezen. [EMHASS en tokens](planner.md)
4. Controleer het overzicht voor je de instellingen opslaat. Volg de melding over de configuratiecontrole en een Core-herstart bij gewijzigde YAML. De checklist toont daarna de eerstvolgende ontbrekende meting of koppeling. [Alle vereisten](vereisten.md)

Heb je al een werkend plan? Neem in **EMHASS en prognoses** de SOC-grenzen en rendementen van je bestaande model over. Bij een historische huisprognose kies je een vergelijking met hetzelfde dagtype of met de drie voorafgaande kalenderdagen. Selecteer eventuele kwartiersensoren voor extra apparaatverbruik dat nog niet in de basisprognose zit. Voor de terugleververgoeding kun je een vast bedrag, een kwartiersensor met eindprijzen of de onderdelen van je eigen contract kiezen. De wizard laat je bestaande model- en tariefkeuzes bij herconfiguratie behouden.

Ontbreekt een onderdeel? [Open de stappen voor je meter, tarieven of EMHASS](onderdelen.md).

### Vergelijken met je bestaande accuregeling

Heb je de volledige pakketten geplaatst en staat het pakket nog in het meekijkprofiel? Open de installatiehulp opnieuw en kies **Proefplanning naast mijn bestaande regeling instellen**. Selecteer je meetbronnen, contract, prognoses en modelwaarden. Je bestaande regeling kan de accu tijdens het vergelijken blijven aansturen. Deze route schrijft alleen de gekozen bronnen en plannerinstellingen.

Vergelijk plannen vanaf hetzelfde kwartier, met dezelfde beginlading en de volledige rekenhorizon. Controleer de inkoopprijs en prijsband, de verwachte huisvraag en zonproductie, de terugleververgoeding, de vermogensopdracht en de eindlading. Neem daarbij een aparte start van grote apparaten en een dure periode mee. Een bron die de uitvoer van je oude planner kopieert, valt weg als je die planner uitzet. Laat de onafhankelijke bron eerst zelf een nieuw plan voeden. Voor fysieke overname volg je stap 5.

## 4. Controleer een kwartier

Laat de fysieke hoofdschakelaar uit. Vergelijk de meters op het dashboard met P1 en met de VitaPower. Kijk bij **Hulpmiddelen → Statussen** naar `sensor.vp_plan`. Controleer de status, de berekentijd en het begin van het huidige kwartier. De gekleurde stroken op het dashboard staan op dezelfde tijdas als de prijzen. Controleer bij de volgende kwartiergrens of de planner een nieuw plan maakt. [Uitleg over de grafiek en de knoppen](dashboard.md)

## 5. Fysieke accubediening afzonderlijk inrichten

Wil je dat Home Assistant opdrachten naar de accu stuurt? Bevestig je installatieprofiel in de wizard. Geef het aantal netfasen, het aantal complete VitaPower-hoofdunits en het aantal VitaMate-uitbreidingen op. Kies je het stekkerprofiel, bevestig dan ook dat de groep met de andere aangesloten apparaten voldoende ruimte heeft. Kies een vaste eigen groep met vermogensvrijgave alleen wanneer dat op jouw installatie van toepassing is. Kies bij drie fasen de bekende accufase. Bij twijfel of meerdere hoofdunits kun je meekijken. Controleer bij een ondersteund profiel de bedrade LAN-verbinding, de P1-metingen en de grenzen van je aansluiting en accugroep. [Profielen en vermogensgrenzen](compatibiliteit.md) De wizard laat je **VitaPower NL** afzonderlijk bekijken en de installatie apart bevestigen.

**Geef een actieve opdracht eerst vrij via de regelaar die haar heeft verstuurd.** VitaPower NL laat onbekende opdrachten bij het starten ongemoeid. Controleer in Energy Life beide instellingen voordat je de sturing inschakelt. Kies **Eigen gebruik** en laat **Energiezuinige modus** op **Uit** staan. De pakketinstallatie en de keuze voor de driver zijn afzonderlijk van de fysieke hoofdschakelaar. Die schakelaar begint na een Core-herstart uit.

Volg de driverhandleiding, koppel ook de teruggelezen vermogensopdracht en de storingssignalen van dezelfde accu. Gebruik daarna de fysieke proef om bij een kleine opdracht de werkelijke reactie van accu en P1 te controleren. Ga pas over op **Automatisch** als de proef klopt. [Driver installeren en controleren](driver.md) · [Eerste fysieke proef en vrijgeven](hardware.md)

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

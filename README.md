# AlphaESS VitaPower met Home Assistant en EMHASS

Met deze integratie volg je je **AlphaESS VitaPower 3600 AC** in Home Assistant. Wil je ook slim laden? EMHASS plant de goedkope kwartieren. De lokale regeling stemt het accuvermogen af op je huisverbruik, zonnestroom en de ruimte op je aansluiting.

<!-- ha-marketplace:exclude-start -->
[![Open de VitaPower-repository in de Marktplaats](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=JA16122000&repository=vitapower-emhass-nl&category=integration)

**[Wat heb ik nodig?](#net-een-accu-gekocht)** · [Past mijn opstelling?](#past-mijn-opstelling) · [Installeren](#installeren-via-de-marktplaats) · [Dashboard in actie](#zo-ziet-het-dashboard-eruit) · [Wat is er nieuw?](https://github.com/JA16122000/vitapower-emhass-nl/releases) · [Bijwerken](docs/bijwerken.md) · [Vraag of probleem melden](https://github.com/JA16122000/vitapower-emhass-nl/issues)
<!-- ha-marketplace:exclude-end -->

Ik ontwikkel en onderhoud dit project vrijwillig in mijn vrije tijd. Ervaringen, meetvoorbeelden en suggesties zijn welkom.

> **Sinds 1 januari 2027 hebben we nieuwe versienummers.** We gebruiken jaar, maand en volgnummer. De eerste stabiele versie van januari wordt **2027.1.0**. De toevoeging **b1** in **2027.1.0b1** betekent eerste bèta. [Zo werken de nieuwe versies](docs/bijwerken.md#versienummers-vanaf-2027)

De huidige pakketversie is **2027.1.0b10**. [Bèta voor handmatige installatie](docs/releases/2027.1.0b10.md)

<!-- ha-marketplace:exclude-start -->
[![Pakketcontrole](https://github.com/JA16122000/vitapower-emhass-nl/actions/workflows/controle.yml/badge.svg?branch=main)](https://github.com/JA16122000/vitapower-emhass-nl/actions/workflows/controle.yml)
[![Stabiele versie](https://raw.githubusercontent.com/JA16122000/vitapower-emhass-nl/downloadstatistieken/stabiel.svg)](https://github.com/JA16122000/vitapower-emhass-nl/releases/latest)
[![Totaal aantal ZIP-downloads sinds 0.6.13](https://raw.githubusercontent.com/JA16122000/vitapower-emhass-nl/downloadstatistieken/totaal.svg)](https://github.com/JA16122000/vitapower-emhass-nl/tree/downloadstatistieken)
[![Downloads van de nieuwste stabiele versie](https://raw.githubusercontent.com/JA16122000/vitapower-emhass-nl/downloadstatistieken/laatste.svg)](https://github.com/JA16122000/vitapower-emhass-nl/tree/downloadstatistieken)
[![Steun de ontwikkeling via Tikkie](https://raw.githubusercontent.com/JA16122000/vitapower-emhass-nl/downloadstatistieken/tikkie.svg)](https://tikkie.me/pay/u23194hdu4596oe647vk)
<!-- ha-marketplace:exclude-end -->

<!-- vp-migration:start -->

> [!WARNING]
> 🟠 **Versie ouder dan 0.6.24? Lees dit vóór je bijwerkt.**
>
> Sinds 0.6.24 krijg je de installatiehulp, Modbus-driver en dashboardkaart samen via HACS. Je kiest zelf wanneer je bijwerkt en herstart. VitaPower schrijft niet meer in `configuration.yaml`.
>
> Volg het [stappenplan voor de overstap](docs/bijwerken.md).
>
> 1. Maak een volledige back-up en controleer die. Zet **VitaPower automatisch bijwerken** uit en wacht tot lopende acties klaar zijn.
> 2. Zet de fysieke sturing uit. Controleer of de omvormer is vrijgegeven. Alleen 0 W is onvoldoende. Schakel de oude koppeling **AlphaESS VitaPower (Modbus)** uit. Bewaar de bestanden en registervermeldingen.
> 3. Verwijder alleen de oude verwijzing naar `/local/vitapower-plan-card.js` uit `extra_module_url` of de dashboardbronnen, ook als er een versienummer achter staat.
>
> Werk losse regelbestanden zelf bij. Controleer entiteiten, metingen en grenzen vóór je de sturing inschakelt.
>
> **Alleen uitlezen?** Geen extra kaart of YAML nodig. Voor de uitgebreide grafiek installeer je zelf [Statistics Graph Chart Card](https://github.com/cataseven/Statistics-Graph-Chart-Card) via HACS.

<!-- vp-migration:end -->

## Net een accu gekocht?

Begin met **Home Assistant Core 2026.11.3 of hoger** en een beheerdersaccount. De integratie bevat de installatiehulp, de lokale Modbus-driver en de eigen dashboardkaart. Kies hieronder wat je wilt doen.

| Je wilt… | Wat heb je nodig? |
|---|---|
| De accu uitlezen | Eén VitaPower 3600 AC via een netwerkkabel, het lokale IP-adres en een vrije Modbus-verbinding. Je hebt hiervoor geen P1-meter, EMHASS, YAML of toegangstokens nodig. |
| Meekijken met een bestaande koppeling | Je huidige meetwaarden en het voorbeeldbestand `vitapower-monitor.yaml` voor het statusdashboard. Laat de bestaande koppeling de accu uitlezen. |
| Een kwartierplan maken | De aanvullende bestanden, EMHASS, de acculading, je contractprijzen en een verbruiksprognose. Voor zonnepanelen kun je Forecast.Solar, Solcast of eigen kwartierwaarden kiezen. Zonder panelen kies je **Geen PV meenemen**. |
| De accu laten regelen | Ook actuele P1-metingen van de accufase, een bevestigd installatieprofiel, passende stroom- en vermogensgrenzen en een geslaagde installatiecontrole. De fysieke bediening begint uit. |

[Van de doos naar je eerste dashboard](docs/start.md) · [Alle vereisten per onderdeel](docs/vereisten.md) · [Meters, tarieven en EMHASS koppelen](docs/onderdelen.md)

## Past mijn opstelling?

In de praktijk is getest met **één VitaPower 3600 AC van 8 kWh op één fase**. Er zijn ook profielen voor 4, 12 en 16 kWh en voor een driefasenaansluiting. De werking daarvan is nog niet in de praktijk bevestigd. Het pakket ondersteunt alleen de VitaPower 3600 AC.

| Netaansluiting | Wat kan de regeling? |
|---|---|
| Eén fase | Regelen met actuele, samenhangende metingen van nettovermogen, spanning en stroom. Je kunt zelf geschikte sensoren van [Tibber Pulse](docs/tibber-pulse.md) selecteren. Fysieke sturing met Pulse is nog niet in de praktijk bevestigd. |
| Drie fasen | Regelen op de bevestigde accufase L1, L2 of L3 met de drie originele meetkanalen van die fase op één **HomeWizard P1 (HWE-P1)**. Tibber Pulse voldoet niet aan deze voorwaarde. |
| Onbekende accufase, alleen een driefasentotaal of meerdere hoofdunits | Meekijken en een proefplan maken. Laat de fysieke sturing uit. |

Met een stekker begrenst het pakket laden en ontladen op **800 W**. Na een geschikte vaste aansluiting door een gekwalificeerde installateur en vrijgave door AlphaESS geldt maximaal **2.000 W voor 4 kWh** of **3.680 W voor 8, 12 en 16 kWh**. Lagere limieten blijven gelden. [Profielen, uitbreidingsmodules en meetvoorwaarden](docs/compatibiliteit.md)

## Installeren via de Marktplaats

1. Ga naar **Instellingen → Marktplaats** (HACS) en zoek **VitaPower met EMHASS (NL)**. Vind je de integratie nog niet? Gebruik de knop hieronder.
2. Kies **Installeren**. Laat **Pre-release** uit voor de stabiele versie. Herstart Home Assistant zelf als daarom wordt gevraagd.
3. Ga naar **Instellingen → Apparaten & diensten → Integratie toevoegen** en zoek **VitaPower installatiehulp**. Kies **Alleen uitlezen zonder EMHASS** voor een nieuwe koppeling of **Zelf het statusdashboard toevoegen** als je al een koppeling hebt.

[![Open de VitaPower-repository in de Marktplaats](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=JA16122000&repository=vitapower-emhass-nl&category=integration)

**Wil je plannen of sturen?** Maak eerst een back-up. Plaats zelf de benodigde bestanden uit `Home-Assistant-installatie.zip` van dezelfde versie als de integratie. Kies in de installatiehulp **Planning en lokale sturing voorbereiden**. De installatiehulp laat zien welke wijzigingen je zelf in `configuration.yaml` moet aanbrengen. Installeer EMHASS zelf of gebruik je bestaande server. [EMHASS koppelen op Home Assistant OS of Container](docs/onderdelen.md#emhass)

> **Controleer de energiezuinige modus in Energy Life.** In de spaarstand pauzeren de AC- en back-upuitgang. Zet de functie uit als je apparaten afhankelijk zijn van de back-upuitgang. Ook voor automatische sturing adviseren we uit voorzorg **Uit**. Of een lokale Modbus-opdracht de accu kan wekken, is nog niet bevestigd. [Uitleg en stappen](docs/energiezuinige-modus.md)

**[VitaPower installatiehulp openen](https://my.home-assistant.io/redirect/config_flow_start/?domain=vitapower_setup)** · [Installatie stap voor stap](docs/installatie.md) · [Een eerdere versie bijwerken](docs/bijwerken.md)

<!-- vp-news:start -->
## Nieuw in 0.6.27 · Zelf kiezen wanneer je het dashboard ververst

Als er een nieuwe versie van de plankaart klaarstaat, kun je eerst je werk opslaan. Klik daarna op **Pagina herladen**. De installatiecontrole en de meetsensoren gebruiken voortaan de tijdzone die Home Assistant al heeft geladen.

Ook als netverkoop op **Alleen met knop** staat, herkent de regeling nu stilstand vlak bij de ontlaadgrens. Bij automatische levering aan het huis kan de regeling dan teruggaan naar 0 W. Je ingestelde grenzen blijven gelden.

[Alle wijzigingen en het updateadvies](docs/releases/0.6.27.md) · [Installeren](docs/installatie.md)
<!-- vp-news:end -->

Met **Vooruit plannen** kan EMHASS tussen twee prijspieken bijladen. Na het koken kun je een overschot met **Verkopen** verkopen of automatische verkoop inschakelen. Het pakket houdt de verwachte avondvraag en een instelbare buffer apart. [Planningsstrategie en netverkoop instellen](docs/planner.md#vooruit-plannen-en-een-avondoverschot-verkopen)

## Zo ziet het dashboard eruit

Voeg voor het volledige dashboard zelf het [dashboardbestand en de grafiekkaart](docs/dashboard.md) toe. In **Thuisaccu** zie je per kwartier wat stroom kost, wanneer de accu laadt en hoeveel energie er naar verwachting overblijft.

### VitaPower 0.6.26 in actie

Wat gebeurt er als de waterkoker afslaat? Van links naar rechts zie je hoe **nul op de meter (NOM)** werkt, hoe je de accu **bedient** en welke **meetpunten** je kunt volgen. Klik op een animatie om die te vergroten.

<p align="center">
  <a href="docs/afbeeldingen/0.6.26/nom.gif"><img src="docs/afbeeldingen/0.6.26/nom.gif" width="32%" alt="Rekenvoorbeeld van de waterkoker, de accu en het stroomnet in de stand NOM"></a>
  <a href="docs/afbeeldingen/0.6.26/bediening.gif"><img src="docs/afbeeldingen/0.6.26/bediening.gif" width="32%" alt="Home Assistant-bediening met alle standen, het kwartierplan, verkopen en de accureserve"></a>
  <a href="docs/afbeeldingen/0.6.26/sensoren.gif"><img src="docs/afbeeldingen/0.6.26/sensoren.gif" width="32%" alt="Scrollend overzicht van 132 meetpunten uit één installatie, verdeeld over 15 schermen"></a>
</p>

[NOM · 50 seconden](docs/afbeeldingen/0.6.26/nom.gif) · [Bediening · 1 minuut](docs/afbeeldingen/0.6.26/bediening.gif) · [Sensoren · 77 seconden](docs/afbeeldingen/0.6.26/sensoren.gif)

**Liever in je eigen tempo?** Bekijk de [waterkoker en de bedieningskaarten](docs/dashboard-in-beeld.md) of de [15 sensorschermen](docs/sensoren-in-beeld.md). De animaties gebruiken voorbeeldwaarden. Het tempo van de animatie zegt niets over de reactiesnelheid van de omvormer.

**Praktijkproef** · Bij één wissel van **Ontladen** naar **Automatisch** bleef de opdracht op 590 W. De elf metingen rond de wissel lagen tussen 587 en 592 W. [Bekijk de meetgrafiek en de voorwaarden voor doorleveren](docs/dashboard-in-beeld.md#praktijkproef).

<details>
<summary><strong>Eerdere beelden uit 0.6.19 en 0.6.2</strong></summary>

De opnamen van 0.6.19 laten zien hoe het [kwartierplan](docs/afbeeldingen/accuplan.gif), [handmatig laden](docs/afbeeldingen/bediening.gif) en [verkopen](docs/afbeeldingen/verkopen.gif) er toen uitzagen. Je kunt ook het [oude sensoroverzicht met 13 schermen](docs/afbeeldingen/sensoren.gif) openen.

In de [praktijkopname van de meters](docs/afbeeldingen/vitapower-in-actie.gif) levert de accu bij verkoop **880 W**. Daarvan gaat **499 W** naar het net en ongeveer **381 W** naar het huis. Even later laadt de accu met **800 W**.

[Breed dashboard uit 0.6.2 met fictieve waarden](docs/afbeeldingen/thuisaccu.png)

</details>

<details>
<summary><strong>Bekijk de instellingen voor prijsbron, regeling en Energy Life</strong></summary>

Op de kaart **Prijsbron en regeling** kies je je strategie. Onderaan kun je voor **Laden** en **Ontladen** de vermogens uit Energy Life invullen. Met **0** blijft de planner voor die richting de bestaande instellingen gebruiken.

![Prijsbron en regeling met de optionele invoervelden voor Energy Life](docs/afbeeldingen/energy-life.png)

</details>

[Installeren via de Marktplaats](#installeren-via-de-marktplaats) · [Dashboard en losse kaarten](docs/dashboard.md)

## Eerdere wijzigingen

Hier lees je wat er per versie veranderde. **Sinds 0.6.24** werk je de integratie, de ingebouwde driver en de dashboardkaart samen bij via de Marktplaats (HACS). Je beheert de losse bestanden voor de planning en sturing zelf. Lees de [instructies voor de stabiele versie](docs/bijwerken.md) of de [stappen voor bèta 2027.1.0b9](docs/releases/2027.1.0b9.md#bijwerken).

## Nieuw in 2027.1.0b10 · Terug naar het plan na een huispiek

Na een huispiek kan de regeling een kleine, stabiele restvraag herkennen en de tijdelijke extra ontlading beëindigen. De planner rekent dan direct opnieuw. Deze bèta verbetert ook de controle van 0 W, de verwerking van P1-metingen en de AC-cyclusmeting. [Lees wat je naast HACS moet bijwerken](docs/releases/2027.1.0b10.md#bijwerken).

## Nieuw in 2027.1.0b9 · Rust bij een nieuw plan

De planner vergelijkt bij bevestigde slaap de kosten van nu en later ontladen. De driver controleert de nulopdracht ook bij de overgang naar een echte vermogensvraag. [Uitleg en voorwaarden](docs/releases/2027.1.0b9.md#bijwerken)

## Nieuw in 2027.1.0b8 · Herstarten tijdens de slaapstand

Bij een geplande Core-herstart kun je een bevestigde nulopdracht eenmalig tien minuten laten gelden. De eerste installatie vereist nog de bestaande onderhoudsprocedure. [Voorwaarden en stappen](docs/releases/2027.1.0b8.md#bijwerken)

## Nieuw in 2027.1.0b7 · EMHASS-app

[Ondersteuning voor de officiële app 0.22.0](docs/releases/2027.1.0b7.md). De app werk je afzonderlijk bij.

## Nieuw in 2027.1.0b6 · EMHASS

[Voorbereiding op EMHASS 0.22.0](docs/releases/2027.1.0b6.md). De officiële app heeft een eigen versie.

## Nieuw in 2027.1.0b5 · Meetvertraging en hervatten na een onderbreking

Als een nieuwe meting van de ontladende accu vlak voor de tijdgrens binnenkomt, kan Home Assistant die eerder verwerken. Na vrijgave wacht de automatische regeling bij een verlopen meetset met een nieuwe nulopdracht. De diagnose laat zien waar tijd verloren gaat en volgt hoe kleine huispieken zich ontwikkelen.

**Gebruik je de sturing?** Werk ook de meettemplate, de twee regelbestanden en het pakketbestand bij. [Wat er verandert en hoe je bijwerkt](docs/releases/2027.1.0b5.md#bijwerken)

## Nieuw in 2027.1.0b4 · Bevestiging van opdrachten en een tweede huispiek

De driver kan een vertraagd antwoord op een al geschreven opdracht controleren zonder opnieuw te schrijven. Na een bevestigde nulopdracht kan de regeling een tweede huispiek eerder oppakken als de metingen aantonen dat de accu in rust is. De optionele prijskoppelingen controleren eerst of je ze gebruikt en of Home Assistant ze heeft geladen.

**Gebruik je de sturing?** Werk de regeltemplate, het pakketbestand en de aanwezige prijsbestanden voor Tibber en Nord Pool bij. [Meetresultaten en installatie](docs/releases/2027.1.0b4.md#bijwerken)

## Nieuw in 2027.1.0b3 · Reageren op opeenvolgende metingen

Bij een huispiek gebruikt VitaPower de recente net- en accumetingen die bij dezelfde opdracht horen. Een nieuwe beoordeling kan een kleinere tussenstap voorstellen voordat de vorige opdracht opnieuw wordt bevestigd. Een geringe restvraag na een piek kan het volgende laadkwartier niet meer blijven blokkeren.

**Gebruik je de sturing?** Neem ook `custom_templates/vitapower_control.jinja`, `packages/vitapower_control.yaml` en `vitapower-pakket.json` over. [Meetresultaten en installatie](docs/releases/2027.1.0b3.md#bijwerken)

## Nieuw in 2027.1.0b2 · Piekopvang in stappen

Als een apparaat in stappen opwarmt, kan de accu na twee passende metingen eerder bijspringen. Neemt de vraag al tijdens het opbouwen af, dan kan de regeling ook eerder een deel van de ontlading terugnemen. De diagnose toont hoe lang de omvormer na een bevestiging nodig had voor de eerste zichtbare verandering en voor het bereiken van het doel.

**Gebruik je de sturing?** Werk ook het losse bestand `custom_templates/vitapower_control.jinja` en de versie in `vitapower-pakket.json` bij. [Meetresultaten en installatie](docs/releases/2027.1.0b2.md#bijwerken)

## Nieuw in 2027.1.0b1 · Rust en hervatten

Een korte huispiek die alweer wegvalt of een heel klein automatisch laadplan hoeft de wachtende omvormer niet meer te wekken. Bij een echte wekactie vraagt de driver de bestaande automatisering één keer om opnieuw te rekenen zodra de omvormer online is. De diagnose laat ook zien of de accu na een bevestigde laadopdracht nog kort stroom leverde.

Vanaf 0.7.0b10 volstaat de integratie-update voor de regeling. Alleen het versiebestand van de losse installatie is gewijzigd. [Voorwaarden, proeven en bijwerken](docs/releases/2027.1.0b1.md)

## Nieuw in 0.7.0b10 · Wekken, ontlaadgrens en aanvullende metingen

Met 0.7.0b10 sluiten we op 1 januari de bètareeks van december af. Volgende uitgaven gebruiken de nieuwe kalendernummering.

Tijdens het wekken kan de omvormer al vermogen leveren voordat de sturing terug is. De driver houdt die fase apart bij. Valt de huisontlading bij de ondergrens weg, dan kan de regeling dit eerder herkennen met de bestaande AC- en DC-metingen. Na één gemiste extra meting kan een eerder goed gelezen register al op zijn volgende gewone beurt terugkomen.

**Vanaf b9** werk je bij de uitgebreide regeling naast de integratie alleen `vitapower-pakket.json` bij. Vanaf b6, b7 of b8 neem je ook `custom_templates/vitapower_control.jinja` over. Gebruik je een oudere versie, neem dan ook `packages/vitapower_control.yaml` over.

De [waarschuwing voor de energiezuinige modus](docs/energiezuinige-modus.md) blijft gelden.

[Installatie en testresultaten](docs/releases/0.7.0b10.md) · [Vorige bèta](docs/releases/0.7.0b9.md)

## Nieuw in 0.6.26 · Doorleveren bij een standwissel

Levert de accu al stroom aan je huis? **NOM** kan een stabiele ontlading van **Automatisch** of **Ontladen** overnemen. Bij de overstap van **NOM** of **Ontladen** naar **Automatisch** kan de accu blijven leveren als het nieuwe plan op tijd klaar is. Daalt de huisvraag plotseling, dan kan de regeling eerder afregelen bij teruglevering.

Gebruik voor deze functie de integratie en de [bijbehorende regelbestanden](docs/bijwerken.md) samen. Bij een richtingswissel in NOM blijft de controle van de nulstand gelden.

[Alle wijzigingen en het updateadvies](docs/releases/0.6.26.md) · [Installeren](docs/installatie.md)

## Nieuw in 0.6.25 · Eerder bijsturen bij wisselend huisverbruik

Springt een groot apparaat aan of uit? Zodra er een complete P1-meting is, kan VitaPower het gewenste accuvermogen eerder opnieuw berekenen. In **Nul op de meter (NOM)** wacht de regeling bij kleine verhogingen onder 50 W eerst af of de afwijking aanhoudt. Hoe snel de accu het gevraagde vermogen levert, hangt ook af van de omvormer.

Voor de lokale regeling moesten gebruikers bij de overstap van 0.6.24 naar 0.6.25 ook [vier bestanden voor meting en sturing](docs/releases/0.6.25.md) zelf bijwerken. Voor alleen uitlezen volstond de update via HACS.

[Alle wijzigingen en het updateadvies](docs/releases/0.6.25.md) · [Installeren](docs/installatie.md)

## Nieuw in 0.6.24 · Eén integratie voor de accu en de bediening

In 0.6.24 kwamen de installatiehulp, de Modbus-driver en de dashboardkaart samen in één integratie. De eigen updater verviel. Je kiest zelf wanneer je via HACS bijwerkt en wanneer je Home Assistant herstart. VitaPower laat je configuratie, andere integraties en hun updatemeldingen ongemoeid.

**Gebruik je een versie van vóór 0.6.24?** Maak eerst een volledige back-up en controleer die. Zet daarna **VitaPower automatisch bijwerken** uit en volg het [stappenplan voor de overstap](docs/bijwerken.md#direct-overstappen-naar-de-nieuwste-stabiele-versie). Schakel de fysieke sturing uit, controleer of de omvormer is vrijgegeven en schakel de oude koppeling uit voordat je de ingebouwde driver verbindt.

Voor de uitgebreide grafiek is [Statistics Graph Chart Card](https://github.com/cataseven/Statistics-Graph-Chart-Card) vereist. Installeer die kaart zelf via HACS. Voor alleen uitlezen heb je geen extra kaart of YAML nodig.

Deze uitgave bundelt de verbeteringen uit de proefversies 0.6.21 tot en met 0.6.23. De regeling controleert rond middernacht of de prijzen voor de nieuwe dag gelijk zijn gebleven. Ook nieuw zijn [Nul op de meter](docs/dashboard.md#nul-op-de-meter) en een [schaduwproef met het hervatten van de planning](docs/planner.md#schaduwproef-bij-terugkeer-naar-automatisch).

[Alle wijzigingen en het updateadvies](docs/releases/0.6.24.md) · [Installeren](docs/installatie.md)

## Nieuw in 0.6.20 · Minder laadonderbrekingen als EMHASS bezet is

Rekenen twee planners tegelijk? Dan kan EMHASS een aanvraag tijdelijk weigeren. VitaPower probeert de berekening nu maximaal twee keer opnieuw met actuele meetwaarden. Zo kan een lopende laadopdracht bij een korte weigering doorgaan zolang alle controles slagen.

[Wat gebeurt er als EMHASS bezet blijft?](docs/releases/0.6.20.md) · [Bijwerken](docs/bijwerken.md)

## Nieuw in 0.6.19 · Handmatige bediening bij een nieuw plan

VitaPower controleert bij een nieuw plan of je opdracht voor laden, ontladen, rust of verkopen kan doorlopen. Je doel en eindtijd blijven staan. Bij verkoop zie je vóór de start wat een opdracht tegenhoudt. Extra diagnose laat zien welke meting is weggevallen en wanneer die terugkwam.

[Wat verandert er voor jou?](docs/releases/0.6.19.md) · [Bijwerken](docs/bijwerken.md)

## Nieuw in 0.6.18 · Minder laadpauzes bij een nieuw plan

Verandert tijdens automatisch laden uit het net alleen het geplande vermogen? Dan kan VitaPower doorladen of direct terugregelen zonder eerst naar 0 W te gaan. Beide veiligheidscontroles blijven gelden. Bij **VP regelstatus** kun je terugzien waarom de planner een nieuwe berekening aanvroeg.

[Wanneer kan de accu doorladen?](docs/releases/0.6.18.md) · [Bijwerken](docs/bijwerken.md)

## Nieuw in 0.6.17 · Als de omvormer ontladen bevestigt maar geen stroom levert

Blijft de levering na een bevestigde ontlaadopdracht uit? Dan waarschuwt **Accubediening** je. Alleen bij automatisch ontladen voor je eigen huis kan de regeling het één keer opnieuw proberen. Daalt je huisverbruik, dan verlaagt de regeling het gevraagde vermogen eerder.

[Wanneer probeert de regeling het opnieuw?](docs/releases/0.6.17.md) · [Bijwerken](docs/bijwerken.md)

## Nieuw in 0.6.16 · Minder herstarts en de pakketversie op je dashboard

Vanaf 0.6.16 zag je de pakketversie bij **Accubediening** en de driverversie onder **Technische informatie**. Voor de handleiding was geen extra herstart meer nodig. De toenmalige updater kon na een geslaagde controle ook de accukaart vernieuwen. Sinds 0.6.24 krijg je de kaart samen met de integratie via HACS.

[Wijzigingen en updateadvies](docs/releases/0.6.16.md) · [Zo controleer je de versie](docs/dashboard.md#accubediening)

## Nieuw in 0.6.15 · Zelf kiezen of je bèta’s wilt zien

Bij nieuwe installaties van 0.6.15 stond automatisch bijwerken van stabiele versies standaard aan. Bij bestaande installaties bleef je keuze behouden. De installatiehulp vroeg of je bèta’s wilde zien en vroeg voor elke bèta apart om bevestiging. Sinds 0.6.24 kies je een bèta zelf in de Marktplaats (HACS).

[Wijzigingen en updateadvies](docs/releases/0.6.15.md) · [Bèta’s bekijken en installeren](docs/bijwerken.md#een-testversie-proberen)

## Nieuw in 0.6.14 · Voorrang voor je laadpaal

De optie staat **standaard uit**. Met een geschikte sessiesensor en een vermogensmeting op de accufase kun je de auto voorrang geven. Tijdens de laadsessie ontlaadt de regeling de thuisaccu niet. Bijladen mag alleen volgens plan en binnen de resterende ruimte.

[Laadpaalvoorrang instellen](docs/onderdelen.md#laadpaalvoorrang) · [Wijzigingen en updateadvies](docs/releases/0.6.14.md)

## Nieuw in 0.6.13 · Downloadtellers op GitHub

De stap van 0.6.12 naar 0.6.13 was optioneel. De accuregeling bleef gelijk.

Vanaf 0.6.13 haalde de Marktplaats de installatiebestanden als één ZIP op. GitHub telt ook updates en herhaalde downloads mee. De tellers worden elk uur bijgewerkt.

[Downloads per versie](https://github.com/JA16122000/vitapower-emhass-nl/tree/downloadstatistieken) · [CSV downloaden](https://raw.githubusercontent.com/JA16122000/vitapower-emhass-nl/downloadstatistieken/downloads.csv) · [Wat verandert er bij installatie?](docs/releases/0.6.13.md)

## Nieuw in 0.6.12

Gaat een grootverbruiker aan terwijl de accu volgens plan laadt? De regeling controleert eerder hoeveel laadvermogen nog past en houdt bij weinig netruimte een kleine marge aan. Na een bevestigde 0 W kan het laden eerder hervatten als de P1-meter en de omvormer samen voldoende stabiele metingen leveren.

Bij een onderbreking kun je beter zien of de P1-metingen wegvielen of welke grens een laadopdracht tegenhield. De cyclusmeter kan vóór de eerste ontlading een iets verlate AC-meting opvangen als de accu in rust blijft. De veiligheidscontroles en de meetgrens tijdens een lopende cyclus blijven gelijk.

[Alle zes verbeteringen en beide regressieproeven](docs/releases/0.6.12.md) · [Een korte P1-onderbreking terugzoeken](docs/onderdelen.md#een-korte-onderbreking-terugzoeken) · [Herstel van de accusturing](docs/hardware.md#wat-je-ziet-bij-een-onderbreking) · [Bijwerken](docs/bijwerken.md)

## Nieuw in 0.6.11

Bij **Laden** kies je één laaddoel. De kaart berekent standaard de omvormergrens en geeft de omvormer waar mogelijk één meetstap van 0,4 procentpunt extra ruimte. Home Assistant stopt op het gekozen doel. Door uitloop kan de accu hoger eindigen. De ingestelde maximale acculading blijft gelden.

De kaart controleert na de doelstop de werkelijke eindstand. De regeling verwerkt de P1-waarden vóór de accustand en herkent korte laadpauzes met hervatting. Een voorstel om het vermogen af te bouwen blijft een berekening.

[Wat verandert er en waarom?](docs/releases/0.6.11.md) · [Accubediening](docs/dashboard.md#accubediening) · [Bijwerken](docs/bijwerken.md)

## Nieuw in 0.6.10

Pas het vermogen van een tijdelijke opdracht aan en houd de totale energie en geschatte kosten of opbrengst van de hele sessie in beeld. De kaart controleert ook of de gekozen hoeveelheid past bij de beschikbare tijd en accuruimte. Na een kwartierwissel kan de prijsindicatie zich herstellen. Bij terugkeer naar **Automatisch** kan de eigen driver kort 0 W vasthouden terwijl het nieuwe plan wordt berekend.

[Alle vier de verbeteringen](docs/releases/0.6.10.md) · [Accubediening](docs/dashboard.md) · [Bijwerken](docs/bijwerken.md)

## Nieuw in 0.6.9

De vensters voor **Laden**, **Verkopen**, **Reserve** en de vijf snelkeuzes openen weer in Home Assistant. Controleer vermogen, doel en looptijd en kies **Start nu**. **Sluiten** annuleert de invoer. De kaart toont ook wat de accu werkelijk doet.

In 0.6.9 kon de toenmalige installatiehulp een update voorbereiden terwijl de regeling actief bleef. Bij geschikte vervolgupdates volstond daardoor één herstart. Sinds 0.6.24 kies je zelf het moment van bijwerken en herstarten.

Na een herstart kon de regeling bij een stabiele accu voortaan kort wachten op een goedkopere geplande laadbeurt.

[Wijzigingen en voorwaarden](docs/releases/0.6.9.md) · [Accubediening](docs/dashboard.md) · [Bijwerken](docs/bijwerken.md)

## Nieuw in 0.6.8

Bij **Automatisch** met **Vooruit plannen** stopt de opvang van onverwachte huispieken standaard bij 20% acculading. Vanaf 21% mag de accu weer bijspringen. De aparte grens voorkomt dat een korte piek de accu vlak voor het volgende laadmoment verder leegtrekt. Geplande ontlading volgt je gewone reserve. Ook na een update blijven je eigen reserve en de keuze voor automatisch aanvullen behouden.

[Alle standaardwaarden en voorbeelden](docs/releases/0.6.8.md) · [Instellen op het dashboard](docs/dashboard.md) · [Bijwerken](docs/bijwerken.md)

## Correctie in 0.6.7

De regelaar beëindigt de laadaanvraag ook als de omvormer vlak voor het doel zelf stopt. [Hoe de laatste meetstap wordt herkend](docs/releases/0.6.7.md).

## Nieuw in 0.6.6

In 0.6.6 kon je een minimumreserve kiezen en bepalen wanneer de accu die mocht aanvullen. De regeling kon een goedkopere laadbeurt afwachten als het plan en de gemeten daling daar ruimte voor lieten. Bij een nieuwe installatie en bij de overstap naar 0.6.6 stond automatisch aanvullen standaard uit.

Op het dashboard kun je laden of verkopen tot een gekozen tijd, hoeveelheid energie of accupercentage. De eerste bereikte grens beëindigt de opdracht. Je ziet ook waarom de P1-meting is afgekeurd en of de omvormer een externe opdracht bevestigt.

[Alle negen wijzigingen en de reden per wijziging](docs/releases/0.6.6.md) · [Bediening](docs/dashboard.md) · [Bijwerken](docs/bijwerken.md)

## Sinds 0.6.4

**De accu kan sneller bijspringen én terugregelen.** Denk aan een koffieapparaat dat twee keer kort opwarmt. Bij **Automatisch** met **Vooruit plannen** kijkt Home Assistant of de accu de vorige opdracht al stabiel uitvoert. Als ook de P1-meter die verandering heeft kunnen meten, kan de regeling eerder reageren op de volgende piek of op het uitvallen van de belasting.

[Hoe de piekregeling werkt](docs/planner.md#sneller-reageren-op-korte-verbruikspieken) · [Changelog 0.6.4](docs/releases/0.6.4.md) · [Bijwerken en controleren](docs/bijwerken.md)

## Sinds 0.6.3

In 0.6.3 kwam de optie **Alleen uitlezen zonder EMHASS** beschikbaar. Sinds 0.6.24 zit de driver in de integratie. Controleer of de Modbus-verbinding vrij is en vul het lokale IP-adres in. Je ziet onder meer het laadpercentage en het actuele vermogen bij het apparaat in Home Assistant. In deze stand stuurt de driver geen opdrachten naar de accu. Je hebt geen apart dashboard, P1-meter, tarieven of toegangstokens nodig.

[Aan de slag met alleen uitlezen](docs/installatie.md#alleen-uitlezen-zonder-emhass) · [Wijzigingen in 0.6.3](docs/releases/0.6.3.md)

## Sinds 0.6.2

**Laat EMHASS rekenen met je instellingen uit Energy Life.** Op het dashboard onder **Prijsbron en regeling → Energy Life** kun je nu apart invullen hoeveel watt de accu mag laden en ontladen volgens de app. Je kunt beide velden op **0** laten staan. Dan blijft de planning werken zoals je gewend bent.

Na een wijziging rekent de planner opnieuw. Een lagere bestaande grens blijft gelden. Je hoeft de accu hiervoor niet opnieuw te koppelen.

[Wat is er nieuw in 0.6.2?](docs/releases/0.6.2.md) · [De appgrenzen invullen](docs/dashboard.md#energy-life) · [Bijwerken en controleren](docs/bijwerken.md)

## Sinds 0.6.1

**In 0.6.1 werd VitaPower NL de standaarddriver.** De lokale driver volgt het vermogen aan de huiszijde ongeveer iedere 0,9 seconde. Je ziet afzonderlijk wat de planner vraagt, welke opdracht de accu bevestigt en wat de omvormer werkelijk levert. De driver gebruikt je bevestigde installatieprofiel en controleert de accufase en actuele grenzen voor hij een opdracht verstuurt.

**Waar gaat de energie heen?** Bekijk het omvormerrendement tijdens 30 seconden stabiel laden of ontladen. Met de optionele meting van het [AC-cyclusrendement](docs/dashboard.md#ac-cyclusrendement) zie je ook hoeveel energie je na een hele cyclus terugkrijgt. Extra diagnose helpt om vertragingen, meetuitval en verschillen tussen de cellen te onderzoeken.

**Gebruik je nog 0.6.0, b37 of b38?** De toenmalige updater kon een door het pakket beheerde driver overzetten. Sinds 0.6.24 koppel je de ingebouwde driver zelf. Volg hiervoor het [stappenplan voor de overstap](docs/bijwerken.md#direct-overstappen-naar-de-nieuwste-stabiele-versie).

**Wil je alleen meekijken via je bestaande koppeling?** Laat die de accu uitlezen, kies **Zelf het statusdashboard toevoegen** en plaats zelf het [dashboardbestand](docs/dashboard.md).

[Alle wijzigingen in 0.6.1](docs/releases/0.6.1.md) · [Bijwerken en controleren](docs/bijwerken.md) · [De ingebouwde driver koppelen](docs/driver.md)

### Moet ik de laadgrens uit de app ook in Home Assistant invullen?

**Nee, je hoeft de waarde uit Energy Life niet over te nemen.** Bij een [praktijkproef met VitaPower NL](docs/hardware.md#laadgrens-in-energy-life) bevestigde de accu een opdracht van 3.680 W. Met de appgrens op 3.200 W bleef het gemeten laadvermogen na het opbouwen tussen 3.198 en 3.202 W.

De planner kan de appinstelling niet uitlezen. Wil je dat hij ook met het lagere vermogen rekent, vul dan op het dashboard de [optionele Energy Life-velden](docs/dashboard.md#energy-life) in. Pas de waarde daar zelf aan als je de appinstelling wijzigt.

## Wat zie je op het dashboard?

| Onderdeel | Waar dient het voor? |
|---|---|
| Installatiecontrole | Laat zien welke koppeling of meting je nog moet invullen. |
| [Prijsgrafiek en planning](docs/dashboard.md) | De gekleurde prijslijn toont vandaag en morgen. Onder de lijn zie je laden, ontladen, rust en eventuele verkoopkansen. |
| [P1, accuvermogen en dagtellers](docs/hardware.md) | Vergelijk het plan met netafname, lading en de werkelijk verplaatste energie. |
| [Leverancier of eigen prijsbron](docs/prijzen.md) | Koppel Zonneplan, Tibber, een eigen all-in-prijsreeks of je Nederlandse [tariefblad](docs/marktcontract.md). |
| [Kwartierplanning](docs/planner.md) | Laat EMHASS rekenen met je verbruik, zon, capaciteit en het verloop van de tarieven. |

Het volledige dashboard is beschikbaar als YAML-voorbeeld met vier naaldmeters en de prijsgrafiek. Voor de uitgebreide grafiek installeer je zelf [Statistics Graph Chart Card](https://github.com/cataseven/Statistics-Graph-Chart-Card). De grafiek toont de kwartierprijzen met kleurverloop, de gemeten en verwachte acculading en aparte stroken voor het accuplan en verkoop. Kies een lokale PV-vermogensmeter in de wizard als je ook live zonneproductie wilt zien.

## Wanneer doet de accu wat?

In **Automatisch** kijkt de regeling eerst in welke prijsband het huidige kwartier valt. In de goedkope band kan de planner netstroom inkopen. In de middenband kan de accu een werkelijk gemeten zonneoverschot opnemen. In de dure band regelt de accu richting nul op de meter zolang er voldoende lading en vermogen beschikbaar is. Als tijdens het koken de huishoudvraag toeneemt, kan de fysieke ontlading daardoor hoger uitvallen dan het getal uit het kwartierplan.

**Laden** vraagt direct laadvermogen binnen de ingestelde grenzen. **Ontladen** volgt de actuele netafname. **Stand-by** vraagt bij ingeschakelde fysieke bediening nul watt. De **hoofdschakelaar voor fysieke bediening** bepaalt of dit pakket de accu mag aansturen. Het vrijgeven van de bediening aan de VitaPower en het vasthouden van nul watt zijn twee verschillende handelingen.

Vanaf **0.5.0b30** bewaart een tijdelijke communicatiepauze je keuze op de hoofdschakelaar. De regeling hervat automatisch zodra fysieke vrijgave en geldige regelvoorwaarden zijn bevestigd; herhaalde storingen krijgen een langere wachttijd. Een handmatige uitstand blijft uit. Ook na een Core-herstart blijven nieuwe opdrachten geblokkeerd tot de opstartcontroles zijn geslaagd. [Onderbrekingen en automatisch herstel](docs/hardware.md#wat-je-ziet-bij-een-onderbreking)

Vanaf **0.5.0b31** loopt de fysieke aansturing door tijdens normale herberekeningen en kwartierwissels. De planner bereidt de volgende rij vooraf voor, met een korte gecontroleerde overlap. Laden blijft laden, ontladen blijft ontladen en rust blijft rust totdat de nieuwe geldige planrij overneemt. De korte opdrachtlooptijd, stop bij uitval en actuele elektrische grenzen blijven gelden. [Planoverdracht](docs/planner.md)

Vanaf **0.5.0b32** voorkomt de laadregeling dat een oudere accumeting een lopende verlaging weer ongedaan maakt. Minder laden mag direct; verhogen vereist een bevestigde en bereikte vorige opdracht en een bijgewerkte netmeting. De hoofd- en groepsgrenzen blijven gelden. [Laadterugkoppeling](docs/releases/0.5.0b32.md)

Vanaf **0.5.0b33** bewaart de kwartieroverdracht de lopende actie totdat de berekening uit het nieuwe kwartier gereed is. Een vooruitberekende rust- of laadrij kan daardoor geen korte ongewenste tussenstap veroorzaken. [Kwartieroverdracht](docs/releases/0.5.0b33.md)

Vanaf **0.5.0b34** vervangt een mislukte herberekening een nog geldig plan niet meer. De overdracht blijft begrensd tot één minuut na de oorspronkelijke kwartiergrens, ook als de voorbereiding mislukt. Herberekeningen gebruiken alleen de resterende tijd in het lopende kwartier. De ontlaadregeling voorkomt een dubbele correctie door vertraagde net- en accumetingen. **VP regelstatus** bewaart een compacte momentopname van plan, regelvoorstel, opdracht en terugmelding voor onderzoek naar een onderbreking. Een nieuw geldig plan dat economisch rust kiest, wordt wel direct overgenomen. [Continuïteit en regelstatus](docs/releases/0.5.0b34.md)

Vanaf **0.5.0b35** gebruikt ook de ondersteuning bij onverwachte huispieken deze meetbewaking. De pieksensor en de vermogensregeling beoordelen dezelfde terugkoppeling voordat zij een piek als beëindigd beschouwen. Daarmee kan een vertraagde netmeting tijdens een lopende vermogensverandering niet meer via de aparte piekselectie een nulopdracht afdwingen. Een echte beëindiging van de extra vraag en alle fysieke grenzen blijven gelden. [Piekondersteuning tijdens meetvertraging](docs/releases/0.5.0b35.md)

Vanaf **0.5.0b36** bewaakt ook het gewone ontladen naar huis de opbouw van een nieuwe opdracht. Een netmeting die al op de accureactie reageert, kan samen met een oudere accumeting ten onrechte op verdwenen huisvraag lijken. De regeling houdt de lopende opdracht daarom begrensd vast totdat de opbouw bruikbaar is waargenomen. Zo voorkomt zij een onnodige nulopdracht of reeks terugregelen en weer verhogen. Gemeten netexport en de actuele fysieke grenzen blijven voorgaan. [Reactie tijdens het opbouwen van ontladen](docs/releases/0.5.0b36.md)

## Bereik van deze uitgave

De herstartproeven van **0.7.0b1** gebruiken een gesimuleerde omvormer. Ze tonen nog niet aan dat een echte accu bij een herstart kan blijven laden of ontladen. Geef een bestaande accuregeling eerst vrij en schakel de oude koppeling uit voordat je de ingebouwde driver verbindt. [Eerste proef](docs/hardware.md)

De [MIT-licentie](LICENSE) geldt voor de eigen pakketcode. De gebundelde, aangepaste Modbus-driver en de daarin opgenomen bronnen hebben afzonderlijke licenties en naamsvermeldingen. Zie [driver en licenties](docs/driver.md). De [oorspronkelijke Modbus-integratie](https://github.com/onsmam/HA-Alphaess-vitapower) hoef je niet apart te installeren. [Home Assistant-pakketten](https://www.home-assistant.io/docs/configuration/packages/) · [EMHASS](https://emhass.readthedocs.io/en/latest/)

## Controles

De [testinstructies en verificatiestatus](docs/testen.md) beschrijven wat al is nagekeken, welke controles in GitHub Actions kunnen draaien en hoe je thuis de eerste proef uitvoert.

## Accubediening op je eigen dashboard

Op het volledige VitaPower-dashboard staat de bediening al. Wil je dezelfde kaart op een eigen dashboard? Kies in de bewerkstand **Kaart toevoegen → Handmatig**, plak dit blok en sla op. De kaart gebruikt dezelfde lokale module als de planningsgrafiek. [Tijdelijke opdrachten, snelkeuzes en reserve](docs/dashboard.md#accubediening)

<details>
<summary>Toon YAML voor Accubediening</summary>

```yaml
type: custom:vitapower-bediening
```

</details>

# VitaPower bijwerken

## Bijwerken naar 0.6.14

De optionele [laadpaalvoorrang](onderdelen.md#laadpaalvoorrang) staat na de update uit. Wil je deze functie gebruiken, werk dan de volledige installatie inclusief VitaPower NL bij. Zonder laadpaal is de overstap vanaf 0.6.12 of 0.6.13 voor deze functie niet nodig.

## In 0.6.13

De Marktplaats haalt vanaf 0.6.13 de installatiehulp en de bijbehorende bestanden op als één ZIP. Je volgt dezelfde stappen als voorheen. GitHub telt hoe vaak die ZIP wordt opgehaald, ook bij updates. De lokale driver, regeling en instellingen veranderen bij een overstap van 0.6.12 naar 0.6.13 niet.

## In 0.6.12

Bij automatisch gepland laden kan de regeling eerder reageren op een plotselinge verbruiksstijging. Bij weinig netruimte houdt ze een deel daarvan vrij om de kans op een geweigerde opdracht te verkleinen. Hiervoor hoef je niets in te stellen. Na de update kun je bij een laadpauze de [P1-status](onderdelen.md#een-korte-onderbreking-terugzoeken) en de [driverdiagnose](driver.md#diagnose-van-een-korte-onderbreking) vergelijken.

Sinds 0.6.11 geef je bij handmatig laden vanuit het dashboard één doel op. De regeling berekent de omvormergrens standaard zelf en kan de omvormer één meetstap van 0,4 procentpunt extra ruimte geven. De ingestelde laadlimiet blijft gelden. Ververs een open dashboard na de update. Controleer of het venster **Laden** je doel toont en of de automatische planning weer actueel is.

Gebruik **VitaPower volledige installatie** om de installatiehulp, de beheerde lokale driver en de regelbestanden samen te vernieuwen. Bij alleen uitlezen blijft de sturing uit. Je hoeft de accu niet opnieuw te koppelen.

Controleer na de herstart **VP bediening**. Vanaf 0.6.10 werken de overdracht naar Automatisch en de sessiemeting met de bijgewerkte bediening, het regelsjabloon en VitaPower NL uit dezelfde volledige installatie. Nieuwe en bijgewerkte installaties met piekopvang gebruiken standaard een aparte piekgrens van 20% en hervatten vanaf 21%. Controleer op de [bedieningskaart](dashboard.md) de reden bij een blokkade. Ververs een geopende dashboardpagina om de nieuwe kaart te laden.

Je bestaande minimumreserve, keuze voor automatisch aanvullen en vermogenslimieten blijven behouden. Zonder eerdere instelling is de reserve 10% en staat automatisch aanvullen uit. Een hogere apparaatgrens of een hoger modelminimum blijft gelden. Controleer vóór inschakelen het minimum, het maximale herstelvermogen en de wachttijd. De regeling kan anders direct stroom uit het net afnemen als de accu al onder de ingestelde grens staat. Laat de beveiligingen van het apparaat actief. Een eigen dashboard kan de nieuwe [bedieningskaart](dashboard.md) apart toevoegen. Automatiseringen die rechtstreeks de stand Laden selecteren moeten over naar de begrensde actie `vitapower_setup.opdracht`.

Controleer bij automatische regeling of `binary_sensor.vp_idle_import` aanwezig is. De sensor mag uit staan. Hij gaat alleen aan wanneer een bevestigde nulopdracht, een rustig omvormervermogen en voldoende netafname tegelijk zichtbaar zijn. De regeling controleert daarna of het plan ontladen toestaat.

Een herstart onderbreekt een lopende cyclusmeting. De update kan eerdere, afgebroken meetpogingen niet terughalen. [Lees hoe de cyclusmeter werkt](dashboard.md#ac-cyclusrendement).

### Overstappen vanaf oudere versies

**Vanaf 0.6.1** krijg je twee [optionele velden voor Energy Life](dashboard.md#energy-life) op het standaarddashboard met planner. Beide beginnen op 0. Je hoeft de installatiehulp niet opnieuw te doorlopen. Zie je de velden na de volledige update nog niet, vernieuw dan de dashboardpagina.

**Vanaf 0.6.0, 0.5.0b37 of 0.5.0b38** omvat de volledige update ook de overstap naar VitaPower NL voor een herkende, beheerde driver.

Maak voor een handmatige update een back-up. Voor de stabiele versie 0.6.14 kan **Pre-release** uit blijven staan. De lokale limieten blijven staan.

- **VitaPower automatisch bijwerken staat aan.** Laat de volledige update afronden. De regeling pauzeert tijdelijk. Home Assistant Core kan twee keer herstarten.
- **Je werkt zelf bij.** Kies bij **Instellingen → Updates** de update **VitaPower volledige installatie**. Is alleen de installatiehulp bijgewerkt, volg dan de stappen onder [Als de Marktplaats VitaPower al beheert](#als-de-marktplaats-vitapower-al-beheert). Werk ook via de installatiehulp de beheerde driver bij als je uitsluitend de losse onderdelen vernieuwt.
- **Je kijkt alleen mee of gebruikt een andere driver.** De update voegt geen fysieke sturing toe en neemt een losse oorspronkelijke driver niet vanzelf over. Voor een bewuste overstap kies je [VitaPower NL installeren of bijwerken](driver.md).
- **Je hebt bestanden zelf aangepast of een eerdere driverbewerking onderbroken.** Bewaar je wijzigingen. Rond een onderbroken bewerking eerst af via de installatiehulp. Onbekende wijzigingen in beheerde bestanden stoppen de update.

Controleer na afloop of **VitaPower volledige installatie** versie **0.6.14** toont. Onder **Vermogen setpoint** hoort het attribuut `driver` **VitaPower NL 0.6.14** te tonen. Kijk bij automatische sturing of actuele metingen en een nieuw kwartierplan beschikbaar zijn. Een eerdere handmatige opdracht start je zo nodig opnieuw.

**Gebruik je eigen tussensensoren?** Controleer bij uitblijvende sturing of het AC-vermogen, de acculading en het teruggelezen vermogen rechtstreeks van dezelfde VitaPower komen. Kies in de wizard de bijbehorende sensoren van de driver. De waarden voor vermogen, spanning en stroom van de P1-meter moeten bij een opdracht maximaal vijf seconden oud zijn. Bij drie fasen horen ze bij de gekozen accufase van één HomeWizard P1. [De juiste bronnen kiezen](compatibiliteit.md)

Rond bij een nieuwe installatie eerst de koppeling met de accu af voordat je de volledige update inschakelt voor een gestuurde installatie. Meekijken kan zonder deze koppeling.

## De volledige installatie automatisch bijwerken

Vanaf **0.5.0b25** kun je bij de entiteiten van **VitaPower installatiehulp** de schakelaar **VitaPower automatisch bijwerken** aanzetten. Deze staat bij een nieuwe installatie uit. De installatie controleert GitHub iedere vijf minuten op gepubliceerde VitaPower-uitgaven die de projectcontroles hebben doorstaan. Bij het inschakelen vanaf een bèta worden ook volgende bèta-uitgaven gevolgd. Losse commits op `main` worden niet geïnstalleerd.

De updater werkt de installatiehulp via de Marktplaats bij en plaatst daarna ook de bijbehorende pakketten, sjablonen, grafiek en al beheerde bewaakte driver. Je eigen meters, contracten, vermogenslimieten, plannerinstellingen, tokens en aangepaste dashboardindeling blijven behouden. Een onbekende wijziging in een beheerd bestand stopt de update en geeft een melding; die wordt niet overschreven. De oorspronkelijke onsmam-integratie wordt niet vanzelf vervangen door onze driver.

Bij de stap van **0.6.8 naar 0.6.9** kan Core nog tweemaal herstarten. De oude installatiehulp begint de update. Vanaf een draaiende **0.6.9** haalt de Marktplaats eerst de installatiehulp op terwijl de bestaande regeling nog actief is. De updater wacht hiervoor niet op een bepaalde acculading, prijs of huisvraag.

In dezelfde versiereeks met ongewijzigde installatiemodules en installatiescripts controleert de updater het pakket vooraf. Pas na bevestigde vrijgave worden driver en configuratie geplaatst. Na configuratiecontrole kan één herstart van Core volstaan. Bij gewijzigde installatiecode of een andere versiereeks kan een extra herstart nodig zijn om de nieuwe installatiehulp te laden. De Raspberry Pi blijft aan. Tijdens de onderbreking kan de omvormer zelfstandig laden of ontladen.

De updater bevestigt de volledige versie pas na verificatie. Hervatting van een eerder actieve automatische regeling vereist het bevestigde profiel, een nieuwe planning en verse metingen. Een eerdere handmatige opdracht wordt niet herhaald. Bij [automatisch aanvullen](dashboard.md#automatisch-aanvullen) kan de regeling na een herstart al met een korte reeks stabiele metingen beoordelen of wachten op een goedkopere geplande laadbeurt verantwoord is.

De update-entiteit toont ook de lopende stap, de doelversie en een eventuele fout. Bij een onderbroken verbinding wordt de controle herhaald. EMHASS zelf, Home Assistant, andere kaarten en apparaatfirmware vallen buiten deze projectupdates. Die hebben hun eigen updateprocedure.

Vanaf **0.5.0b29** behoudt de watchdog bij een tijdelijke communicatieonderbreking de keuze op de fysieke hoofdschakelaar en pauzeert hij alleen de uitvoering. Na een Core-herstart blijft die keuze ook bewaard, terwijl de uitvoering wacht op bevestigde vrijgave en twintig seconden geldige controles. Een nieuwe installatie begint uit en een handmatige uitstand blijft uit. Stond een oudere versie al uit na een watchdog-stop, controleer dan de vrijgave en zet de hoofdschakelaar eenmaal bewust aan. [Herstelvoorwaarden](hardware.md#wat-je-ziet-bij-een-onderbreking)

## Beschikbare versies in de Marktplaats

Als je VitaPower via de Marktplaats hebt geïnstalleerd, verschijnen beschikbare versies en hun wijzigingen onder **Instellingen → Updates**. Voor een via een link toegevoegd project controleert Home Assistant dit met de gekoppelde GitHub-account ongeveer elke 48 uur. Het installeren van een update is een aparte keuze.

Wil je ook de bètaversies zien? Open **Instellingen → Marktplaats → VitaPower met EMHASS NL** en schakel **Pre-release** in. Is die schakelaar verborgen, activeer eerst de bijbehorende entiteit. Een versienummer met een `b`, zoals `0.5.0b1`, is een bèta. Een stabiele uitgave, bijvoorbeeld `0.5.0`, verschijnt ook bij gebruikers die alleen stabiele updates volgen. De Marktplaats toont het versienummer en de tekst van de gepubliceerde GitHub-release. [Hoe Home Assistant nieuwe versies toont](https://contributors.home-assistant.io/marketplace/guides/releases/)

Voor een melding op je telefoon kun je in de automatiseringseditor de update-entiteit van dit project kiezen. Gebruik de overgang **Uit → Aan** als trigger en selecteer als actie **Stuur een melding** naar jouw telefoon. [Voorbeeld van een updatemelding](https://www.home-assistant.io/integrations/marketplace/#automation-show-a-notification-when-an-update-is-available)

Vanaf **0.5.0b21** gebruikt de planningsgrafiek Statistics Graph Chart Card. De wizard neemt de kaart via de Marktplaats mee wanneer je **Pakketbestanden en dashboard bijwerken** bevestigt. De kaartnaam `custom:vitapower-plan-card` blijft gelijk, zodat bestaande VitaPower-kaarten na de update dezelfde nieuwe grafiek gebruiken. Een bestaande ApexCharts-installatie blijft beschikbaar voor andere dashboards.

## Hoe komen verbeteringen van onsmam en EMHASS hier terecht?

Het project plant elke vijf minuten een GitHub-controle van de stabiele uitgaven van de onsmam-driver, de EMHASS-rekenkern en de EMHASS-app voor Home Assistant OS. Bij een nieuwe versie van de oorspronkelijke driver wordt de referentie met opstartbeveiliging gecontroleerd. Wijzigingen voor de eigen driver VitaPower NL worden afzonderlijk beoordeeld en getest. Een proef met een virtuele accu controleert de bediening. De plannertest laat de echte EMHASS-server een kwartierplan uitrekenen met verzonnen meterstanden en tarieven. Als de combinatie slaagt en het wijzigingsvoorstel is beoordeeld, verschijnt een nieuwe VitaPower-bèta. In de versienotities lees je wat is veranderd en of je de driver moet bijwerken. Bij een conflict of mislukte controle blijft de vorige uitgave beschikbaar.

De VitaPower-release verschijnt op GitHub. Je kunt deze handmatig installeren of volledige automatische updates inschakelen zoals hierboven. Zonder die schakelaar werk je een door VitaPower beheerde driver via de installatiehulp bij. Laat automatisch bijwerken van de oorspronkelijke onsmam-driver uit zolang je deze aangepaste variant gebruikt. EMHASS zelf werk je bij via de app van Home Assistant OS of op je eigen EMHASS-server.

## Als de Marktplaats VitaPower al beheert

1. Draait de fysieke regeling, zet dan **VP fysieke regeling inschakelen** uit. Wacht tot de accu de vrijgave heeft bevestigd. Bij de ondersteunde driver zie je de onderliggende Modbus-stand **auto** en **Dispatch op afstand** op **uit**. Maak een back-up van Home Assistant.
2. Open de VitaPower-update bij **Instellingen → Updates** of via de repository in de **Marktplaats**. Lees de opmerkingen bij de versie en installeer de update. Staat de gewenste bèta er nog niet bij? Open in de repository **Pre-release**. [Updates via de Marktplaats](https://contributors.home-assistant.io/marketplace/guides/releases/)
3. Volg de herstartmelding van Home Assistant voor de bijgewerkte integratie. Ga daarna naar **Instellingen → Apparaten & diensten → VitaPower installatiehulp → ⋮ → Opnieuw configureren**. Kies **Pakketbestanden en dashboard bijwerken** als deze optie wordt aangeboden. De Marktplaats werkt de installatiehulp bij. De wizard toont welke bestanden daarbuiten ook een update nodig hebben. Controleer het overzicht en bevestig.
4. Doorloop de configuratiecontrole in **Hulpmiddelen → YAML** en herstart Home Assistant Core wanneer de wizard daarom vraagt. Open **VitaPower** in de zijbalk en controleer de installatiestatus, de actuele P1- en SOC-metingen en het nieuwe kwartierplan. Gebruik voor de driver de afzonderlijke procedure. [Driver bijwerken](driver.md)

**Overstappen vanaf 0.4 of eerder?** Open na het bijwerken van de pakketbestanden en de Core-herstart de bestaande installatiehulp opnieuw. Bevestig het installatieprofiel voor jouw woning en accu. Tot dan blijft fysieke sturing geblokkeerd. Controleer je bestaande stroom- en vermogenslimieten voordat je de fysieke proef herhaalt. [Profiel kiezen](compatibiliteit.md)

Heb je eerder het statusdashboard gekozen en wil je nu de volledige planning? Kies bij **Opnieuw configureren** voor **Planning en lokale sturing voorbereiden**. De zijbalkingang blijft **VitaPower**.

## Als je eerder de handmatige 0.1-, 0.2- of 0.3-bèta installeerde

Maak eerst een back-up van je HA-configuratie. Bewaar je lokale meter- en prijsinstellingen, de privétokens in `planner/config.json`, je dashboard en eventuele eigen wijzigingen. Laat een bestaande accuregelaar de fysieke bediening vrijgeven voordat je een bestaande integratie gaat bijwerken. Controleer onder **Instellingen → Apparaten & diensten** of **VitaPower installatiehulp** al is toegevoegd.

Voeg daarna de publieke repository toe via de [Marktplaats-installatiestappen](installatie.md). Werk de installatiehulp bij en volg de Home Assistant-melding om Core opnieuw te starten. Open vervolgens de **bestaande** installatiehulp via **Opnieuw configureren**. De begeleide updater toont of de bestanden van jouw eerdere installatie worden herkend. Controleer de voorgestelde bestanden voordat je bevestigt.

Bij eigen wijzigingen kan de wizard melden dat een pad, een YAML-indeling of een bestand afwijkt. Laat de huidige installatie in dat geval op haar plaats. Vergelijk het gemelde bestand met je eigen back-up en de oorspronkelijke distributie voordat je een conflict oplost. De installatiecheck blijft beschikbaar. Een conflict vraagt om een nieuwe voorvertoning. Na een geslaagde plaatsing controleer je de configuratie vóór de herstart.

Na iedere overstap bepaal je zelf of en wanneer je opnieuw fysieke bediening inschakelt. Controleer daarvoor de bevestigde vrijgave, de ingestelde limieten en de metingen. [Fysieke proef](hardware.md)

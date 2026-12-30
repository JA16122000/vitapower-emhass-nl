# VitaPower bijwerken

## Van 0.6.26 naar 0.6.27

Maak eerst een back-up. Gebruik je de lokale regeling, zet dan de fysieke sturing uit en controleer of de omvormer de externe sturing heeft vrijgegeven. Werk VitaPower via HACS bij naar **0.6.27** en herstart Home Assistant. De regelbestanden uit 0.6.26 kun je behouden.

Controleer de installatiestatus, de P1- en accumetingen, de ingestelde grenzen en het kwartierplan voordat je de fysieke sturing weer inschakelt. Vergelijk de opdracht met de terugmelding en het werkelijke vermogen. Ververs een al geopend dashboard eenmalig na deze update. Vanaf de nieuwe kaart kies je zelf wanneer je de pagina herlaadt.

## Van 0.6.24 of 0.6.25 naar 0.6.27

**Alleen uitlezen?** Maak een back-up, werk VitaPower bij via HACS en herstart Home Assistant als daarom wordt gevraagd. Controleer of de metingen weer binnenkomen.

**Gebruik je de lokale regeling?** HACS werkt de integratie en de ingebouwde driver bij. De regelbestanden beheer je zelf.

1. Maak een volledige back-up en controleer of die beschikbaar is. Zet de fysieke sturing uit. Controleer of de omvormer de externe sturing heeft vrijgegeven. Een terugmelding van 0 W alleen is onvoldoende.
2. Werk VitaPower via HACS bij naar 0.6.27. Pak **Home-Assistant-installatie.zip** van [uitgave v0.6.27](https://github.com/JA16122000/vitapower-emhass-nl/releases/tag/v0.6.27) uit in een aparte map.
3. Vergelijk de benodigde bestanden met je exemplaren in de configuratiemap. Neem de wijzigingen samen over en behoud je eigen aanpassingen. Laat onder meer `vitapower/meters.yaml` en `vitapower/hardware.yaml` staan.

   - `custom_templates/vitapower_control.jinja`
   - `packages/vitapower_control.yaml`
   - Alleen als je de meetbestanden van 0.6.25 nog niet hebt overgenomen, werk je ook `custom_templates/vp_meter.jinja` en `packages/vitapower_meters.yaml` bij.

4. Controleer de configuratie en herstart Home Assistant. Controleer de installatiestatus, de P1- en accumetingen, het kwartierplan en je ingestelde grenzen. Schakel de fysieke sturing pas weer in als alles klopt. Vergelijk daarna de gevraagde en bevestigde vermogens met het gemeten accuvermogen.

## Direct overstappen naar de nieuwste stabiele versie

Gebruik je een versie van vóór 0.6.24? Volg dan de stappen hieronder en kies in HACS meteen de nieuwste stabiele versie. Je kunt de tussenliggende versies overslaan.

De integratie, dashboardkaart en Modbus-driver krijgen samen één update in HACS. Optionele bestanden voor de planner en het YAML-dashboard beheer je zelf. De installatiehulp verandert geen bestanden in je configuratiemap.

Sinds 0.6.24 beginnen de GitHub-tags met een **v**. De oude VitaPower-updater herkent alleen versienummers zonder de v. Zo kun je de overstap zelf voorbereiden. Controleer ook je instellingen voor automatische updates in Home Assistant en HACS.

### Vóór je bijwerkt

1. Maak een volledige back-up en controleer of die beschikbaar is. Leg de oude versie, de namen van de bronnen en de ingestelde grenzen vast.
2. Schakel bij een oudere versie **VitaPower automatisch bijwerken** uit. De oude installatie kan anders zelfstandig de nieuwe integratie downloaden voordat je de overstap hebt voorbereid. Wacht tot lopende updates en handmatige acties zijn afgelopen.
3. Zet de fysieke sturing uit. Controleer aan de hand van de externe sturing en de werkelijke metingen dat de overdracht is voltooid. Alleen een bevestigd setpoint van 0 W is onvoldoende.
4. Schakel de oude koppeling **AlphaESS VitaPower (Modbus)** uit bij Apparaten en diensten. Laat de oude bestanden en de registervermeldingen staan. Controleer na een herstart dat de koppeling niet meer is geladen. Open nooit twee verbindingen naar dezelfde accu.
5. Verwijder zelf alleen de oude verwijzing naar `/local/vitapower-plan-card.js` uit de frontendconfiguratie of de dashboardbronnen, ook als de URL eindigt op een versienummer. Laat andere modules staan. Controleer de configuratie.

### Installeren en controleren

1. Installeer VitaPower via HACS en herstart Home Assistant als daarom wordt gevraagd. De optionele [Statistics Graph Chart Card](https://github.com/cataseven/Statistics-Graph-Chart-Card) installeer je zelf voor de uitgebreide grafiek.
2. Werk je met EMHASS of het YAML-dashboard? Pak **Home-Assistant-installatie.zip** uit de [bijbehorende uitgave](https://github.com/JA16122000/vitapower-emhass-nl/releases) in een aparte map uit. Vergelijk de inhoud met je eigen bestanden. Neem de bijbehorende scripts, sjablonen, pakketten en dashboardwijzigingen over. Behoud lokale meter- en tariefinstellingen, tokens, apparaatprognoses en eigen aanpassingen. Voeg geen dubbele pakketten of dashboards toe.
3. Kies **Opnieuw configureren** in de installatiehulp. Koppel eerst de ingebouwde driver. Een oude koppeling wordt nooit automatisch geïmporteerd. Begin bij twijfel met alleen uitlezen. Controleer het apparaat en de nieuwe entiteitsnamen in Home Assistant.
4. Controleer de koppelingen in `vitapower/meters.yaml`, `vitapower/hardware.yaml`, het dashboard, je automatiseringen, scripts en eventuele externe systemen. De oorspronkelijke entiteiten kunnen hun namen behouden. De nieuwe kunnen daardoor eindigen op bijvoorbeeld `_2`. Controleer ook de twee dagtellers en de cyclusmeting. Reken op een nieuw meetvak bij een andere bron.
5. Controleer de getoonde wijzigingen en pas ze waar nodig zelf toe. Controleer de configuratie en herstart zelf. Bevestig het profiel opnieuw met de juiste fase, stroomgrenzen, laadlimieten en reserve. Controleer de installatiestatus en vergelijk een volledig kwartier met P1, de accu en EMHASS.
6. Schakel fysieke sturing pas zelf in na een geslaagde controle. Controleer terugmelding én werkelijk vermogen. Laat de sturing uit als er een oude opdracht, een profielverschil of een ontbrekende meting zichtbaar blijft.

### Als de vorige updater al is begonnen

Kijk eerst welke versie HACS heeft geplaatst en welke versie Home Assistant heeft geladen. Een onderbroken oude update wordt niet automatisch hervat. Bewaar de back-up. Is de configuratie onvolledig, herstel die eerst. Laat de sturing uit tot de koppelingen opnieuw gecontroleerd zijn. De nieuwe versie voert geen achtergebleven update- of hervattingsopdracht uit.

### Terug naar de vorige situatie

Zet de sturing uit en controleer de vrijgave. Schakel de nieuwe koppeling uit voordat je de oude herstelt. Gebruik de back-up van vóór de overstap en controleer na het herstellen opnieuw de koppeling, het plan en de grenzen. Houd rekening met andere wijzigingen die sinds die back-up zijn gedaan.

## Dubbele drivermelding

De oude koppeling en de nieuwe driver gebruiken verschillende domeinen. Alleen jij kiest of je een oude melding nog nodig hebt. VitaPower past de update-entiteiten van andere projecten niet aan.

## Versienummers vanaf 2027

Vanaf 1 januari 2027 gebruiken we jaar, maand en volgnummer. De eerste stabiele versie van januari heet 2027.1.0. Het achtervoegsel b1 in 2027.1.0b1 betekent eerste bèta.

## Een testversie proberen

Kies een bèta alleen bewust in HACS en bekijk eerst de bijbehorende versienotities. Er is geen eigen bètakanaal of automatische updater meer in de installatiehulp.

## De volledige installatie automatisch bijwerken

De oude schakelaar vervalt. Controleer bij elke HACS-update de toelichting over de eventuele losse plannerbestanden. Kies zelf wanneer je de update en een eventuele herstart uitvoert.

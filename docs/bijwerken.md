# VitaPower bijwerken

## Als de Marktplaats VitaPower al beheert

1. Draait de fysieke regeling, zet dan **VP fysieke regeling inschakelen** uit. Wacht tot de accu de vrijgave heeft bevestigd. Bij de ondersteunde driver zie je de onderliggende Modbus-stand **auto** en **Dispatch op afstand** op **uit**. Maak een back-up van Home Assistant.
2. Open de VitaPower-update bij **Instellingen → Updates** of via de repository in de **Marktplaats**. Lees de opmerkingen bij de versie en installeer de update. Staat de gewenste bèta er nog niet bij? Open in de repository **Pre-release**. [Updates via de Marktplaats](https://contributors.home-assistant.io/marketplace/guides/releases/)
3. Volg de herstartmelding van Home Assistant voor de bijgewerkte integratie. Ga daarna naar **Instellingen → Apparaten & diensten → VitaPower installatiehulp → ⋮ → Opnieuw configureren**. Kies **Pakketbestanden en dashboard bijwerken** als deze optie wordt aangeboden. De Marktplaats werkt de installatiehulp bij. De wizard toont welke bestanden daarbuiten ook een update nodig hebben. Controleer het overzicht en bevestig.
4. Doorloop de configuratiecontrole in **Hulpmiddelen → YAML** en herstart Home Assistant Core wanneer de wizard daarom vraagt. Open **VitaPower** in de zijbalk en controleer de installatiestatus, de actuele P1- en SOC-metingen en het nieuwe kwartierplan. Gebruik voor de driver de afzonderlijke procedure. [Driver bijwerken](driver.md)

Heb je eerder het statusdashboard gekozen en wil je nu de volledige planning? Kies bij **Opnieuw configureren** voor **Planning en lokale sturing voorbereiden**. De zijbalkingang blijft **VitaPower**.

## Als je eerder de handmatige 0.1-, 0.2- of 0.3-bèta installeerde

Maak eerst een back-up van je HA-configuratie. Bewaar je lokale meter- en prijsinstellingen, de privétokens in `planner/config.json`, je dashboard en eventuele eigen wijzigingen. Laat een bestaande accuregelaar de fysieke bediening vrijgeven voordat je een bestaande integratie gaat bijwerken. Controleer onder **Instellingen → Apparaten & diensten** of **VitaPower installatiehulp** al is toegevoegd.

Voeg daarna de publieke repository toe via de [Marktplaats-installatiestappen](installatie.md). Werk de installatiehulp bij en volg de Home Assistant-melding om Core opnieuw te starten. Open vervolgens de **bestaande** installatiehulp via **Opnieuw configureren**. De begeleide updater toont of de bestanden van jouw eerdere installatie worden herkend. Controleer de voorgestelde bestanden voordat je bevestigt.

Bij eigen wijzigingen kan de wizard melden dat een pad, een YAML-indeling of een bestand afwijkt. Laat de huidige installatie in dat geval op haar plaats. Vergelijk het gemelde bestand met je eigen back-up en de oorspronkelijke distributie voordat je een conflict oplost. De installatiecheck blijft beschikbaar. Een conflict vraagt om een nieuwe voorvertoning. Na een geslaagde plaatsing controleer je de configuratie vóór de herstart.

Na iedere overstap bepaal je zelf of en wanneer je opnieuw fysieke bediening inschakelt. Controleer daarvoor de bevestigde vrijgave, de ingestelde limieten en de metingen. [Fysieke proef](hardware.md)

# De beveiligde VitaPower-driver installeren

De begeleide VitaPower-installatie kan de lokale Modbus-driver voor de AlphaESS VitaPower 3600 AC plaatsen. Het is een aangepaste kopie van **onsmam 0.4.0** met **opstartbeveiliging 1**. De driver gebruikt de Modbus-verbinding van Home Assistant en bevat de dagtellers van 0.4.0. Je kunt de installatiehulp en het dashboard ook eerst zonder accu verkennen.

## Voordat je de driver plaatst

Sluit de VitaPower aan via haar **LAN-poort**, zoek haar lokale IP-adres op en zet de fabrikant-app op **Eigen gebruik**. Rond wijzigingen aan een bestaande bediening eerst af. Zet de externe regeling uit en controleer dat de batterij de vrijgave bevestigt. Bij de onsmam-driver zie je **Sturing** op `auto`, **Dispatch op afstand** op `off` en het ingestelde vermogen op 0 W. De fabrieksregeling kan dan zelf op het huisverbruik reageren. De VitaPower ondersteunt één Modbus TCP-client tegelijk. Geef een eerder gebruikte Modbus-verbinding vrij voordat deze driver verbinding maakt.

De lokale driver houdt minstens 120 ms pauze tussen het einde van een Modbus-verzoek en het begin van het volgende verzoek aan de VitaPower. Sensoren en sturing delen dezelfde verbinding. Bij snel antwoordende apparaten kan een reeks metingen iets langer duren.

De beveiligde driver schrijft bij het starten een stopopdracht naar de omvormer en leest terug of die is beëindigd. Sluit hem daarom alleen aan op een accu waarvoor je de externe bediening aan dit pakket overdraagt. Deze vrijgave vindt ook plaats wanneer de fysieke hoofdschakelaar van het pakket uit staat.

## De driver vanuit Home Assistant toevoegen

1. Geef de accu eerst vrij zoals hierboven beschreven. Open de **VitaPower installatiehulp** via **Instellingen → Apparaten & diensten → ⋮ → Opnieuw configureren**. Gebruik de begeleide route en kies **Beveiligde Modbus-driver bekijken**.
2. Lees de uitleg en controleer het overzicht. Bevestig het plaatsen van de driver afzonderlijk. Wacht bij een conflict met een andere of lokaal gewijzigde driver. Bewaar dan je bestaande installatie en vergelijk de gemelde bestanden.
3. Controleer de configuratie onder **Hulpmiddelen → YAML**. Herstart **Home Assistant Core** als deze slaagt. Ga naar **Instellingen → Apparaten & diensten → Integratie toevoegen → AlphaESS VitaPower**. Vul het LAN-adres van je eigen accu in. De gebruikelijke poort is 502 en het Modbus-unitnummer is 85. Bij een al geconfigureerde accu open je het bestaande apparaat.
4. Zoek **Vermogen setpoint** op bij dit apparaat in **Hulpmiddelen → Statussen**. Het attribuut **opstartbeveiliging** moet **1** zijn. Controleer de meetkoppelingen en volg daarna de instructies voor [de eerste fysieke proef](hardware.md).

## Herstel en geavanceerd beheer vanuit de bronbestanden

Het meegeleverde hulpprogramma draait op een computer met Python 3.10 of hoger die de HA-configuratiemap kan openen. Het werkt lokaal, ook via een gemounte netwerkshare. Het controleert de volledige inhoud van de drivermap en herkent de oorspronkelijke versies 0.3.0 en 0.4.0, de bekende referentievarianten met beveiliging 1 en de meegeleverde uitgave. Bij een onbekende versie of een eigen wijziging vermeldt het programma de map die je moet vergelijken. Houd Home Assistant op Eigen gebruik zoals hierboven beschreven en laat andere installaties of updates eerst afronden.

Voorbeeld met de uitgepakte installatiebestanden in de huidige map en HA-configuratie in `/config`:

```sh
python3 driver/beheer.py check /config
python3 driver/beheer.py install /config
```

Op Windows, als `H:\` de gedeelde map is waarin je `configuration.yaml` ziet:

```powershell
py -3 .\driver\beheer.py check H:\
py -3 .\driver\beheer.py install H:\
```

Noteer het **herstelnummer** uit de uitvoer. De eerdere drivermap en het installatieverslag staan onder `.vitapower-driver` in de HA-configuratiemap. Een herhaalde installatie van dezelfde inhoud doet niets. Na een onderbreking kun je dezelfde opdracht nogmaals uitvoeren. Het programma rondt eerst de eerdere plaatsing af. Herstart Core na de plaatsing en controleer het hierboven genoemde attribuut.

Wil je de vorige versie terugzetten? Geef de fysieke bediening eerst vrij, laat deze uit en voer uit:

```sh
python3 driver/beheer.py restore /config HERSTELNUMMER
```

Vervang `HERSTELNUMMER` door het nummer van je eigen installatie. Bij een eerste installatie herstelt het programma de eerdere toestand zonder drivermap. Bij een update zet het de eerdere bestanden terug. Herstart vervolgens Core. Een oorspronkelijke 0.3.0- of 0.4.0-driver heeft geen opstartbeveiliging en kan zijn laatst opgeslagen opdracht bij opstarten opnieuw versturen.

## Opstarten, korte opdrachten en toekomstige updates

De driver begint zonder eerder laad- of ontlaadvermogen. Hij geeft de accu eerst vrij en controleert de fysieke terugmelding. Totdat die controle slaagt kan een nieuwe vermogensopdracht niet worden geaccepteerd. Tijdens gezonde regeling bevestigt het pakket een gelijkblijvend vermogen ongeveer iedere vijf seconden opnieuw. Een verse vermogensactie geeft maximaal 25 seconden toestemming, waarvan de driver 3 seconden communicatiemarge aftrekt. De accu krijgt daardoor een resterende looptijd van maximaal 22 seconden gerekend bij het versturen. Vanaf pakket 0.5.0b34 verkort een kwartiergrens deze toestemming niet meer; de schrijver controleert bij iedere opdracht de geldigheid van het plan en de actuele grenzen. Als nieuwe opdrachten uitblijven eindigt de laatste opdracht vanzelf en bepaalt de fabrikantmodus **Eigen gebruik** opnieuw het gedrag. Bij een echte netstoring gelden de eigenschappen van de omvormer zelf.

Een gewijzigde vermogensactie wordt direct via de gedeelde Modbus-verbinding verstuurd. De normale meetronde haalt accu, omvormer, dispatch en systeemfouten ongeveer iedere vijf seconden op en publiceert de resultaten na die ronde. De zichtbare dispatchbevestiging en het gemeten AC-vermogen zijn daarom geen meting van de netwerkrondreistijd. Een bevestigde dispatch bewijst bovendien niet dat het fysieke vermogen al is bereikt. De lokale regeling bewaakt die verschillende meetmomenten; alleen de poll sneller zetten is geen volledige oplossing voor een trage of onrustige reactie.

Deze lokale variant en de oorspronkelijke onsmam-integratie gebruiken dezelfde domeinnaam. Een update vanuit de Marktplaats van de oorspronkelijke driver kan de lokale aanpassingen vervangen. Houd automatisch bijwerken voor deze driver uit. Gebruik voor een nieuwe driveruitgave weer de updateprocedure en controleer na het herstarten het attribuut op het setpoint. Alleen het versienummer `0.4.0` vertelt niet welke bediening geladen is.

Vanaf pakket **0.5.0b24** geeft de driver de accu vrij in een afgewachte afsluitstap, vóór Home Assistant de gedeelde Modbus-verbinding sluit. Eerder kon die verbinding al gesloten zijn wanneer de vrijgave begon. Dat kon `ClientClosedError` en `VitaPower release could not be verified` veroorzaken. Een werkelijk mislukte vrijgave blijft als waarschuwing zichtbaar; de korte looptijd van de laatste opdracht blijft gelden. Na een geslaagde vrijgave verstuurt het later ontladen van de integratie geen tweede stopopdracht over de gesloten verbinding.

Werk hiervoor ook de **beveiligde Modbus-driver** bij via de installatiehulp; alleen de Marktplaats-update van de installatiehulp wijzigt de actieve driver niet. Volg eerst de vrijgave- en updateprocedure hierboven. Na de Core-herstart hoort **Vermogen setpoint** zowel `opstartbeveiliging: 1` als `afsluitbeveiliging: 1` te tonen. Het basisversienummer blijft `0.4.0` omdat de oorspronkelijke onsmam-bronversie niet verandert.

## HA accepteert een opdracht, maar de accu lijkt niets te doen

De schrijfbare **Vermogen setpoint** en de selectiestand **Sturing** tonen wat HA heeft aangenomen. De fysieke entiteiten **Dispatch op afstand**, **Dispatch vermogen** en **AC-vermogen** vertellen wat de accu terugmeldt. Geef bij een melding de tijdstippen, gebruikte acties en deze terugmeldingen door. De volgorde telt: een expliciete setpointactie geeft een korte toestemming; `on` zonder een verse setpointactie start geen opdracht. Die toestemming blijft begrensd door haar oorspronkelijke looptijd, ook bij een kwartierwissel. Een 0 W-opdracht kan worden herkend aan actieve fysieke dispatch met vermogen 0 W, terwijl het AC-vermogen nog enig eigenverbruik kan tonen.

Controleer in Energy Life onder **Batterij → Meer details → Host → Instellingen → Batterij-uitbreiding** of de schakelaar aan staat en welke voortgangsmelding er is. De menuoptie zelf bewijst geen lopende uitbreiding. Volgens AlphaESS schakelt de functie na een geslaagde uitbreiding automatisch uit. Een actieve voorbereiding kan zelf laden of ontladen; de beschikbare documentatie bewijst niet dat die functie iedere Modbus-opdracht blokkeert. Start geen nieuwe uitbreiding om een driverprobleem te testen. [Officiële uitleg van Battery Expansion](https://docs.alphaess.com/apps/energy-life/use-energy-life/device-control/battery-expansion.html)

Vermeld ook de Energy Life-modus, de omvormerfirmware, de SOC en eventuele accufouten. Gebruik één Modbus TCP-client. Op een driefasenaansluiting blijven de fasemetingen en fasegrenzen nodig; de som van de drie P1-fasen vervangt de meting van de accufase niet. Eén VitaPower op een bevestigde L1, L2 of L3 kan actief worden geregeld met de oorspronkelijke fasekanalen van één HomeWizard P1 en het passende aansluitprofiel. Bij een onbekende fase, ontbrekende fasekanalen of meerdere hoofdunits blijft het bij meekijken en proefplanning.

De twee dagtellers beginnen bij de eerste meting en beginnen op lokale middernacht opnieuw. **Energie geladen van net vandaag** is de opname aan de AC-zijde van de batterij, inclusief eigen zonnestroom en omzettingsverlies. **Energie ontladen vandaag** volgt de ontlaadteller van de accu. De cumulatieve waarden van de accu kunnen enkele minuten achterlopen.

De meegeleverde driver en Modbus-bibliotheek vallen onder Apache-2.0. De oorspronkelijke copyrightvermeldingen en de beschrijving van de lokale wijzigingen staan in de drivermap. [Officiële bronversie 0.4.0](https://github.com/onsmam/HA-Alphaess-vitapower/tree/d5b985f36380d5c987135a730438b934509ab3d1)

# Compatibiliteit en herkomst

## Welke opstellingen zijn getest?

De praktijkmetingen van dit project komen van één **VitaPower 3600 AC met één VitaMate (8 kWh)**, een eigen accugroep en een eenfase-P1-meter. Voor andere capaciteiten en voor drie fasen zijn er ook profielen. De werking daarvan is nog niet in de praktijk bevestigd. De [tests met een gesimuleerde omvormer](testen.md) controleren de software. Hoe een echte accu bij de herstartproeven van 0.7.0b1 reageert, is nog onbekend.

Tel in de installatiehulp alleen **volledige hoofdunits**. Een VitaMate is een uitbreiding. Voor één hoofdunit op één bemeten fase gelden de volgende softwaregrenzen bij laden en ontladen.

| Wat staat er bij je thuis? | Geïnstalleerde capaciteit | Met stekker | Vast aangesloten en hoger vermogen vrijgegeven |
|---|---|---|---|
| Alleen de VitaPower 3600 AC | 4 kWh | 800 W | 2.000 W |
| VitaPower + 1 VitaMate | 8 kWh | 800 W | 3.680 W |
| VitaPower + 2 VitaMates | 12 kWh | 800 W | 3.680 W |
| VitaPower + 3 VitaMates | 16 kWh | 800 W | 3.680 W |

AlphaESS specificeert 800 W als standaard netuitgang. Voor het stekkerprofiel begrenst het pakket uit voorzorg **beide richtingen** op 800 W. Het hogere profiel hoort bij een door een gekwalificeerde installateur aangelegde geschikte vaste aansluiting op een aparte groep en een bevestigde vermogensvrijgave. De gebruikte grens is de laagste van het profiel, je eigen instellingen en de actuele grenzen van accu en installatie. Een extra VitaMate verhoogt een eerder ingestelde limiet nooit vanzelf. [Vermogens per uitvoering](https://www.alphaess.nl/pages/vitapower-3600-ac-faq) · [Installatievoorwaarden](https://docs.alphaess.com/nl/products/plug-in/alpha-3600-ac/manual-for-users/installation)

## Welke P1-metingen heb ik nodig?

Voor alleen uitlezen is geen P1-meter nodig. Voor fysieke sturing gebruikt de driver **nettovermogen, spanning en stroom** van dezelfde fase en meetcyclus. De drie bronmeldingen mogen bij de controle maximaal **5 seconden** oud zijn en hooguit **0,6 seconde** uit elkaar liggen. Controleer ook eenheden, tekenrichting en [samenhang van de waarden](onderdelen.md#p1-meldt-steeds-een-afwijkende-samenhang). Een snelle update van één sensor is onvoldoende.

| Aansluiting | Welke bronnen kun je gebruiken? |
|---|---|
| Eén fase | Kies de drie kanalen van de aangesloten fase op dezelfde P1-lezer. Controleer welke fase je meter gebruikt. Je kunt zelf sensoren selecteren als ze aan de meetvoorwaarden voldoen. Voor [Tibber Pulse](tibber-pulse.md) is de fysieke werking nog niet bevestigd. |
| Drie fasen | Kies de accufase (L1, L2 of L3) uit je installatiegegevens. Gebruik de drie originele sensoren van die fase op **één HomeWizard P1 (HWE-P1)**. De driver controleert de herkomst. Tibber Pulse voldoet niet aan deze apparaateis. |
| Onbekende accufase, alleen een driefasentotaal, twee fasen of meerdere hoofdunits | Meekijken en een proefplan maken. Laat de fysieke sturing uit. |

De [VitaPower 3600 AC](https://docs.alphaess.com/downloads/alpha-3600-ac/alpha-3600-ac-user-manual-en-nl.pdf) werkt op één fase. Het totaal van drie fasen kan nul zijn terwijl je op de accufase stroom afneemt. De regeling stuurt daarom bij op die ene fase. Gebruik voor de planning ook verbruiks- en zonneprognoses van de accufase.

## Overige voorwaarden

| Onderdeel | Wat past bij dit pakket? |
|---|---|
| Accu en aansluiting | Voor fysieke bediening bevestig je de accufase, één VitaPower en het passende profiel uit de tabel. De lokale fase, aansluitwijze en vrijgave moeten bij jouw installatie horen. |
| Lokale bediening | **VitaPower NL** is onderdeel van `vitapower_setup`. Het attribuut `driver` op **Vermogen setpoint** toont de actieve versie. |
| Home Assistant | De integratie en de ingebouwde driver vereisen **Home Assistant Core 2026.11.3 of hoger**. Bekijk de [teststatus](testen.md) voor de reikwijdte van de controles. |
| P1 | Netvermogen, spanning en stroom komen van dezelfde netfase en meetcyclus. Snelle, recente P1-telegrammen zijn nodig voor bijregelen richting nul op de meter. |
| Andere accu's | De vereiste terugmeldingen, schrijfcommando's en vermogensrichting zijn modelspecifiek. De referentie dekt geen andere AlphaESS-series of andere accumerken. |

## Modbus-integratie aansluiten

De software reserveert 0,5 A op de bemeten fase. Voor 25, 35 en 40 A is het maximale regelbudget respectievelijk 24,5, 34,5 en 39,5 A. Dit budget geldt voor de combinatie van huis en accu op die fase. Een oud profiel blijft op 24,5 A totdat je de aansluiting opnieuw bevestigt. Een lagere ingestelde aansluitgrens begrenst eerder. De installatiecontrole moet tijdens het regelen actuele profielgegevens leveren. Zodra de wizard een ander profiel opslaat, wacht de regeling op overeenkomende instellingen en actuele terugmeldingen.

1. Verbind de **LAN-poort** van de VitaPower met het thuisnetwerk. Volgens de uitgever stelt dit model Modbus op de bedrade aansluiting beschikbaar en accepteert het één Modbus-TCP-client tegelijk. Controleer of er al een ander proces of een aparte YAML-Modbusverbinding met de accu verbonden is.
2. Gebruik één Modbus-verbinding voor de accu. Bij een bestaande installatie geef je de accu eerst vrij, schakel je de oude koppeling zelf uit en wacht je tot deze volledig is gestopt. Volg de [overstap voor bestaande installaties](bijwerken.md).
3. Open **Instellingen → Apparaten & diensten → VitaPower installatiehulp**. Kies voor alleen lezen **Alleen uitlezen zonder EMHASS**. Voor bediening volg je [de stappen voor de ingebouwde driver](driver.md). Vul het LAN-adres van je accu in. De integratie gebruikt poort `502` en Unit ID `85`.
4. Gebruik bij fysieke sturing de stand **Eigen gebruik** in de **Energy Life-app van AlphaESS**, zoals in de referentieopstelling. Zorg dat één regelaar de accu aanstuurt. Controleer vóór de overdracht dat de Modbus-stand op `auto` staat en dat er geen externe opdracht actief is. Controleer afzonderlijk de [energiezuinige modus](energiezuinige-modus.md). In de spaarstand pauzeren de AC- en back-upuitgang.

VitaPower NL wordt binnen dit project onderhouden. De code is afgeleid van [onsmam/HA-Alphaess-vitapower 0.4.0](https://github.com/onsmam/HA-Alphaess-vitapower/tree/0.4.0). Je hoeft die integratie niet te installeren. [Apache-2.0-licentie van de Modbus-integratie](https://github.com/onsmam/HA-Alphaess-vitapower/blob/0.4.0/LICENSE)

Zie ook de [officiële AlphaESS-uitleg van de modusschakelaar](https://docs.alphaess.com/nl/apps/energy-life/use-energy-life/device-control/modes-switch.html).

## Controleer de vermogensrichting

Onderstaande voorbeelden gelden voor de Nederlandse entiteitsnamen van de referentie. Taal, een afwijkende apparaatnaam of een eigen hernoeming kan een ander ID opleveren. Open het apparaat onder **Instellingen → Apparaten & diensten** en kies de entiteit met de beschreven functie.

| Functie | Voorbeeld in Home Assistant | Betekenis bij laden | Gebruik in dit pakket |
|---|---|---|---|
| Werkelijk vermogen aan huiszijde | `sensor.vitapower_ac_vermogen` | Negatief | Accuvermogen, tekenfactor `1`. Gebruik de AC-meting van de omvormer. |
| Opdracht teruggelezen uit de accu | `sensor.vitapower_dispatch_vermogen` | Negatief | Bevestigd setpoint, tekenfactor `-1`, zodat laden in het pakket positief is. |
| Opdracht instellen | `number.vitapower_vermogen_setpoint` | Positief | Schrijven van het gewenste vermogen. De waarde geeft de aanvraag van Home Assistant weer. |
| Bedrijfsstand instellen | `select.vitapower_sturing` | `on` volgt de aanvraag | `off` houdt 0 W aan. `auto` geeft de lokale bediening vrij. |
| Dispatch op afstand actief | `binary_sensor.vitapower_dispatch_op_afstand` | `on` tijdens externe dispatch | Controle of er daadwerkelijk een externe opdracht actief is. |

Voorbeeld bij stabiel laden met 300 W: de schrijfbare **Vermogen setpoint** toont `+300 W`, de ruwe sensor **Dispatch-vermogen** toont `−300 W` en **AC-vermogen** ligt rond `−300 W`. De genormaliseerde `sensor.vp_confirmed_setpoint` hoort dan `+300 W` aan te geven. Vergelijk de drie waarden terwijl de regeling al draait of tijdens de proef uit de handleiding. De combinatie van de teruggelezen opdracht en de AC-meting laat zien of de omvormer de opdracht ook uitvoert.

## Wat gebeurt er als Home Assistant stopt?

Een nieuwe installatie begint met de fysieke regeling uit. Na een herstart wacht VitaPower NL op twee neutrale terugmeldingen. De driver neemt een onbekende opdracht niet over. De regeling controleert opnieuw de metingen en de voorwaarden voor de gekozen stand. Ga er bij een echte accu niet van uit dat een laad- of ontlaadopdracht tijdens een herstart doorloopt. [Werking en herstel van de driver](driver.md)

De energie-entiteiten uit 0.4.0 tellen geladen en ontladen kWh vanaf de eerste uitlezing. De laadteller meet de opname aan de AC-zijde, inclusief uit zonnepanelen afkomstige energie. [Dagtellers op je dashboard](dashboard.md#dagtellers)

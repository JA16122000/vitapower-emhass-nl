# Compatibiliteit en herkomst

De referentieregeling is gebruikt met een AlphaESS VitaPower 3600 AC van 8 kWh, een eigen accugroep en een eenfase-P1-meter. Dit pakket maakt de instellingen overdraagbaar. Een andere firmware, meter of installatie kan anders reageren. De absolute wattlimieten en elektrische aansluiting horen bij de installatie waarop de regelaar draait.

| Onderdeel | Wat past bij dit pakket? |
|---|---|
| Accu en aansluiting | Eén VitaPower 3600 AC, één bemeten netfase. Een driefasenwoning vereist afzonderlijke bewaking van de fase waarop de accu zit. Gebruik dit profiel daar alleen om mee te kijken. |
| Lokale bediening | Het pakket gebruikt de meegeleverde beveiligde uitvoering van **onsmam/HA-Alphaess-vitapower 0.4.0**. De gemeten opdrachtduur en het kenmerk `opstartbeveiliging: 1` maken het verschil met de standaarduitgave zichtbaar. |
| Home Assistant | De validatieworkflow van dit pakket gebruikt **Home Assistant Core 2026.11.3**. De driver zelf noemt **2026.10.0** als minimum. Zie de teststatus voor de reikwijdte van die controle. |
| P1 | Netvermogen, spanning en stroom komen van dezelfde netfase en meetcyclus. Snelle, recente P1-telegrammen zijn nodig voor bijregelen richting nul op de meter. |
| Andere accu's | De vereiste terugmeldingen, schrijfcommando's en vermogensrichting zijn modelspecifiek. De referentie dekt geen andere AlphaESS-series of andere accumerken. |

## Modbus-integratie aansluiten

1. Verbind de **LAN-poort** van de VitaPower met het thuisnetwerk. Volgens de uitgever stelt dit model Modbus op de bedrade aansluiting beschikbaar en accepteert het één Modbus-TCP-client tegelijk. Controleer of er al een ander proces of een aparte YAML-Modbusverbinding met de accu verbonden is.
2. Installeer de meegeleverde beveiligde driver volgens [Driver installeren en bijwerken](driver.md). Staat er een oudere driver, geef de accu eerst vrij en volg het pad voor een bestaande installatie.
3. Open **Instellingen → Apparaten & diensten → Integratie toevoegen → AlphaESS VitaPower**. Gebruik het LAN-adres van je eigen accu. De standaardpoort is `502` en de standaard Unit ID is `85`.
4. Kies in de **Energy Life-app van AlphaESS** op de VitaPower **Eigen gebruik**. Deze keuze hoort bij de accu en geldt bij iedere energieleverancier. De leverancier kies je in Home Assistant voor de prijsgegevens. Zorg dat één regelaar de schrijfbediening beheert. Controleer voor het inrichten dat de onderliggende Modbus-stand op `auto` staat als de accu aan de app is vrijgegeven.

De standaarddriver wordt door onsmam onderhouden. Deze bèta levert de aangepaste uitvoering apart mee. [Installatie en entiteiten, versie 0.4.0](https://github.com/onsmam/HA-Alphaess-vitapower/blob/0.4.0/README.md) · [Versievereisten voor HACS](https://github.com/onsmam/HA-Alphaess-vitapower/blob/0.4.0/hacs.json) · [Apache-2.0-licentie van de Modbus-integratie](https://github.com/onsmam/HA-Alphaess-vitapower/blob/0.4.0/LICENSE)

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

Voorbeeld bij stabiel laden met 300 W: de schrijfbare **Vermogen setpoint** toont `+300 W`, de ruwe sensor **Dispatch-vermogen** toont `−300 W` en **AC-vermogen** ligt rond `−300 W`. De genormaliseerde `sensor.vp_confirmed_setpoint` hoort dan `+300 W` aan te geven. Vergelijk de drie waarden terwijl de regeling al draait of tijdens de proef uit de handleiding. De combinatie van de teruggelezen opdracht en de AC-meting laat zien of de omvormer de opdracht ook uitvoert. [Definitie van de terugleessensor](https://github.com/onsmam/HA-Alphaess-vitapower/blob/0.4.0/custom_components/alphaess_modbus_vitapower/sensor.py)

## Wat gebeurt er als Home Assistant stopt?

De fysieke hoofdschakelaar van dit pakket begint na een Core-herstart uit. Het plan voor het nieuwe kwartier wordt automatisch opnieuw opgehaald. Zodra je de fysieke regeling weer inschakelt, controleert de regeling de vrijgave en de metingen. De beveiligde driver start op met vrijgeven van de omvormer en controleert de fysieke terugmelding. De oorspronkelijke driver gebruikt andere opstart- en vernieuwingsregels. Controleer daarom na een driver-update de installatiestatus en de eerste laadopdracht. [Werking en herstel van de driver](driver.md)

De energie-entiteiten uit 0.4.0 tellen geladen en ontladen kWh vanaf de eerste uitlezing. De laadteller meet de opname aan de AC-zijde, inclusief uit zonnepanelen afkomstige energie. [Dagtellers op je dashboard](dashboard.md#dagtellers)

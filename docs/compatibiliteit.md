# Compatibiliteit en herkomst

De oorspronkelijke fysieke referentie is één VitaPower 3600 AC met één VitaMate (8 kWh), een eigen accugroep en een eenfase-P1-meter. In de wizard geef je aan hoeveel netfasen en hoeveel **volledige VitaPower-hoofdunits** je hebt. Voor één hoofdunit op één bemeten fase gelden de volgende softwareplafonds bij laden en ontladen.

| Wat staat er bij je thuis? | Geïnstalleerde capaciteit | Met stekker | Vast aangesloten en hoger vermogen vrijgegeven |
|---|---|---|---|
| Alleen de VitaPower 3600 AC | 4 kWh | 800 W | 2.000 W |
| VitaPower + 1 VitaMate | 8 kWh | 800 W | 3.680 W |
| VitaPower + 2 VitaMates | 12 kWh | 800 W | 3.680 W |
| VitaPower + 3 VitaMates | 16 kWh | 800 W | 3.680 W |

AlphaESS specificeert 800 W als standaard netuitgang. Voor het stekkerprofiel begrenst het pakket uit voorzorg **beide richtingen** op 800 W. Het hogere profiel hoort bij een door een gekwalificeerde installateur aangelegde geschikte vaste aansluiting op een aparte groep en een bevestigde vermogensvrijgave. De gebruikte grens is de laagste van het profiel, je eigen instellingen en de actuele grenzen van accu en installatie. Een extra VitaMate verhoogt een eerder ingestelde limiet nooit vanzelf. [Vermogens per uitvoering](https://www.alphaess.nl/pages/vitapower-3600-ac-faq) · [Installatievoorwaarden](https://docs.alphaess.com/nl/products/plug-in/alpha-3600-ac/manual-for-users/installation)

### Meerdere fasen of hoofdunits

De VitaPower 3600 AC werkt op één fase. In een driefasenwoning met één VitaPower kan de som op de P1-meter nul zijn terwijl op de accufase stroom wordt afgenomen of teruggeleverd. Kies in het driefasenprofiel de accufase uit je installatiegegevens (L1, L2 of L3). Selecteer de originele sensoren voor nettovermogen, spanning en stroom van die fase van **één HomeWizard P1 (HWE-P1)**. Het pakket controleert de geregistreerde meetkanalen en het apparaat. De fysieke regeling volgt uitsluitend die fase. Het dashboardvermogen en de nulregeling slaan dan op de accufase. Kies ook passende fasegebonden verbruiks- en PV-prognoses voor je planning. Een woningtotaal, onbekende accufase, twee fasen of meerdere omvormers zijn alleen geschikt voor meekijken of een proefplan. [Technische gegevens VitaPower](https://docs.alphaess.com/downloads/alpha-3600-ac/alpha-3600-ac-user-manual-en-nl.pdf)

| Onderdeel | Wat past bij dit pakket? |
|---|---|
| Accu en aansluiting | Voor fysieke bediening bevestig je de accufase, één VitaPower en het passende profiel uit de tabel. De lokale fase, aansluitwijze en vrijgave moeten bij jouw installatie horen. |
| Lokale bediening | Het pakket gebruikt de meegeleverde beveiligde uitvoering van **onsmam/HA-Alphaess-vitapower 0.4.0**. De gemeten opdrachtduur en het kenmerk `opstartbeveiliging: 1` maken het verschil met de standaarduitgave zichtbaar. |
| Home Assistant | De validatieworkflow van dit pakket gebruikt **Home Assistant Core 2026.11.3**. De driver zelf noemt **2026.10.0** als minimum. Zie de teststatus voor de reikwijdte van die controle. |
| P1 | Netvermogen, spanning en stroom komen van dezelfde netfase en meetcyclus. Snelle, recente P1-telegrammen zijn nodig voor bijregelen richting nul op de meter. |
| Andere accu's | De vereiste terugmeldingen, schrijfcommando's en vermogensrichting zijn modelspecifiek. De referentie dekt geen andere AlphaESS-series of andere accumerken. |

## Modbus-integratie aansluiten

De software reserveert 0,5 A op de bemeten fase. Voor 25, 35 en 40 A is het maximale regelbudget respectievelijk 24,5, 34,5 en 39,5 A. Dit budget geldt voor de combinatie van huis en accu op die fase. Een oud profiel blijft op 24,5 A totdat je de aansluiting opnieuw bevestigt. Een lagere ingestelde aansluitgrens begrenst eerder. De installatiecontrole moet tijdens het regelen actuele profielgegevens leveren. Zodra de wizard een ander profiel opslaat, wacht de regeling op overeenkomende instellingen en actuele terugmeldingen.

1. Verbind de **LAN-poort** van de VitaPower met het thuisnetwerk. Volgens de uitgever stelt dit model Modbus op de bedrade aansluiting beschikbaar en accepteert het één Modbus-TCP-client tegelijk. Controleer of er al een ander proces of een aparte YAML-Modbusverbinding met de accu verbonden is.
2. Installeer de meegeleverde beveiligde driver volgens [Driver installeren en bijwerken](driver.md). Staat er een oudere driver, geef de accu eerst vrij en volg het pad voor een bestaande installatie.
3. Open **Instellingen → Apparaten & diensten → Integratie toevoegen → AlphaESS VitaPower**. Gebruik het LAN-adres van je eigen accu. De standaardpoort is `502` en de standaard Unit ID is `85`.
4. Kies in de **Energy Life-app van AlphaESS** op de VitaPower **Eigen gebruik**. Deze keuze hoort bij de accu en geldt bij iedere energieleverancier. De leverancier kies je in Home Assistant voor de prijsgegevens. Zorg dat één regelaar de schrijfbediening beheert. Controleer voor het inrichten dat de onderliggende Modbus-stand op `auto` staat als de accu aan de app is vrijgegeven.

De standaarddriver wordt door onsmam onderhouden. Dit pakket levert de aangepaste uitvoering apart mee. [Installatie en entiteiten, versie 0.4.0](https://github.com/onsmam/HA-Alphaess-vitapower/blob/0.4.0/README.md) · [Versievereisten voor HACS](https://github.com/onsmam/HA-Alphaess-vitapower/blob/0.4.0/hacs.json) · [Apache-2.0-licentie van de Modbus-integratie](https://github.com/onsmam/HA-Alphaess-vitapower/blob/0.4.0/LICENSE)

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

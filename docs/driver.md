# Ingebouwde Modbus-driver

Vanaf 0.6.24 zit de eigen driver onder `custom_components/vitapower_setup/driver`. De driver gebruikt dezelfde configuratievermelding en hetzelfde domein als de installatiehulp. Er is geen afzonderlijke driverdownload nodig.

## Eerste verbinding

Gebruik [Alleen uitlezen](installatie.md#alleen-uitlezen-zonder-emhass) met een vrije Modbus-verbinding. De driver controleert het adres en de apparaatidentiteit. In de uitleesstand ontbreken de schrijfplatforms. Na het uitschakelen van de oude koppeling kan Home Assistant nog even bezig zijn de verbinding af te sluiten. Wacht dan tot de koppeling volledig gestopt is.

## Overstappen

Volg het [migratieplan](bijwerken.md). Laat slechts één actieve koppeling toe. De integratie controleert geregistreerde koppelingen en haar eigen actieve verbinding. Andere systemen buiten Home Assistant kan ze niet uitsluiten. Sluit die zelf af voordat je de ingebouwde driver koppelt.

## Lokale sturing

Selecteer de ingebouwde driver voor bediening via de installatiehulp. Controleer de meetbronnen en het installatieprofiel zoals beschreven bij [Hardware](hardware.md). De driver wacht op een neutrale overdracht. Een actieve externe opdracht wordt bij koppeling niet stilzwijgend overgenomen. De regeling controleert onder andere het profiel, actuele metingen, de ingestelde grenzen, meldingen van de omvormer en de externe sturing. Controleer zowel de opdracht als het fysieke vermogen.

## Herkomst en licentie

De bestaande eigen NL-driver is voor dit integratiedomein aangepast. De meegeleverde protocolcode is gebaseerd op [onsmam/HA-Alphaess-vitapower](https://github.com/onsmam/HA-Alphaess-vitapower). De bronvermelding, auteursrechten en licentie staan bij [de driver](https://github.com/JA16122000/vitapower-emhass-nl/blob/main/custom_components/vitapower_setup/driver/LICENTIE-UPSTREAM.txt) en [de wijzigingen](https://github.com/JA16122000/vitapower-emhass-nl/blob/main/custom_components/vitapower_setup/driver/WIJZIGINGEN.txt).

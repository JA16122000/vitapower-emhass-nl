# Controles bij de bèta

Versie 0.3.0-beta is geïnstalleerd in een lege, afgeschermde **Home Assistant Core 2026.11.3**, met beide prijsadapters en de meegeleverde VitaPower-driver. Core accepteerde de configuratie en startte. De installatiehulp opende in Home Assistant en toonde welke onderdelen ontbraken. De vier vermogens- en stroomlimieten begonnen op nul. De fysieke hoofdschakelaar stond uit. Ook na het kiezen van **Laden** deed het pakket in die toestand geen aanroep naar de fysieke bedieningsentiteiten. Het instelformulier van de Modbus-driver opende zonder een echte accu te koppelen.

Daarna is Core afgesloten terwijl de pakketkeuze op **Laden** stond. Een tweede Core-proces startte met de bestaande configuratie. De wizard bleef geïnstalleerd. De planner kreeg een nieuwe sessie en de bediening begon op **Automatisch**, met de fysieke hoofdschakelaar uit. De installatiestatus ververste zodra de pakkethelpers beschikbaar waren.

De upgrade is ook uitgevoerd op een uitgepakte kopie van de vorige installatie-ZIP. Eigen instellingen, tokens en aangepaste bestanden bleven behouden. Bij een herhaling herkende het installatieprogramma de al bijgewerkte bestanden. De bron-ZIP bevat dezelfde installatie-ZIP als de losse download.

| Onderdeel | Hoe is het gecontroleerd? |
|---|---|
| Planner en prijsbanden | Voorbeeldreeksen met uur- en kwartierprijzen, zomer- en wintertijd en een lokale HTTP-testserver voor de dry-run. Ook een wijziging van prijzen of HA-sessie tijdens het rekenen is nagebootst. De EMHASS-parser is eerder getoetst met een echt antwoord van versie 0.19.0 met 110 kwartieren. |
| Regeling en driver | Gesimuleerde P1- en accumetingen en een nagebootste Modbus-omvormer. Proeven omvatten lage netspanning, extra huisvraag, verlopen opdrachten, verlies van terugmelding en de overgang over een kwartiergrens. |
| Installatie en dashboard | Schone installatie, eigen koppelingen, gescheiden accutorens, herhaald bijwerken, herstel van de oorspronkelijke driver, dagtellers en de kopieerbare kaarten. De grafiek wordt ook getest met een plan uit een eerdere HA-sessie. |

De fysieke referentie is een **VitaPower 3600 AC van 8 kWh in een eenfasewoning**. De overdraagbare bèta is nog niet met een tweede accu bij een ander huishouden beproefd. Voor je eigen installatie controleer je de tekenrichting, meetwaarden en terugmelding met de [eerste fysieke proef](hardware.md).

De installatie via de Marktplaats, het statusdashboard en de bestandsvoorvertoning zijn toegevoegd in de bèta 0.4. Een afgeronde test van 0.3 hierboven beschrijft de vorige uitgave. Bekijk voor de nieuwe versie de controle-uitkomsten bij de bijbehorende wijziging of release.

## De controles zelf uitvoeren

Ontwikkelaars kunnen de tests vanuit de uitgepakte GitHub-projectmap draaien met Python 3.13 en Node.js. Op Linux of macOS:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install 'Jinja2>=3.1,<4' 'PyYAML>=6,<7' 'markdown-it-py==3.0.0' 'modbus-connection==4.12.8'
python tools/maak_handleiding.py
python -m unittest discover -s tests -v
node --check dashboard/vitapower-plan-card.js
node tests/dashboard.mjs
python tools/maak_uitgave.py ../uitgave-vitapower
```

Kies op de laatste regel een lege of nieuwe uitvoermap buiten de projectmap. De normale installatie verloopt via de Marktplaats en de VitaPower-wizard.

De meegeleverde GitHub Actions-workflow controleert de tests, de offline handleiding en de gebouwde archieven bij een push of pull request. In een wegwerpconfiguratie installeert hij vervolgens de beveiligde driver, controleert de configuratie in de officiële Core-container en start Home Assistant voor de installatietest. Die test gebruikt geen accuhardware.

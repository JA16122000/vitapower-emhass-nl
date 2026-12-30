# Kan ik Tibber Pulse als P1-meter gebruiken?

**Op één fase kun je zelf drie meetbronnen kiezen.** Een Tibber Pulse is nog niet in de praktijk gevalideerd voor automatische accubediening. Het pakket heeft geen aparte Pulse-koppeling die de meetberichten controleert en samenvoegt. [Tibber als prijsbron](prijzen.md) staat hier los van.

**Bij een driefasenaansluiting** vereist de fysieke regeling drie originele meetkanalen van één HomeWizard P1 (HWE-P1) op de gekozen accufase. Met Pulse kun je bij een geschikt nettosignaal wel meekijken of een proefplan maken. Houd het juiste [installatieprofiel](compatibiliteit.md) aan.

## Controleer de metingen zonder de accu te bedienen

1. Laat de regeling uit. Zoek bij [Tibber in Home Assistant](https://www.home-assistant.io/integrations/tibber/) de actuele waarden van dezelfde meter en fase. Ook bij één fase is dit niet altijd L1.
2. Controleer zowel afname als teruglevering. **Netvermogen P1** verwacht één sensor in W of kW. Na omzetting is afname positief en teruglevering negatief. Tibber geeft afname (`power`) en teruglevering (`powerProduction`) apart door. Het nettovermogen is hun verschil binnen hetzelfde meetbericht. Een losse afnamesensor mist de teruglevering. Vervang ontbrekende waarden nooit door nul.
3. Controleer ook de fasespanning in V en de stroom in A. Kies de drie bronnen bij **Netmeter en accu herkennen**. Bij één fase kan de installatiehulp niet zelfstandig vaststellen dat ze van dezelfde meter komen.
4. Bekijk **VP P1 status** en het attribuut `source_reported_ts` van `sensor.vp_grid_power`, `sensor.vp_voltage` en `sensor.vp_grid_current`. De driver accepteert rapporten van maximaal 5 seconden oud met hoogstens 0,6 seconde verschil. Ook vermogen, spanning en stroom moeten onderling kloppen.

**Wat betekent de status `ok`?** Die gaat over de rapporten in Home Assistant. [Tibber](https://developer.tibber.com/api/reference.md) kan berichten bundelen of velden weglaten. [Home Assistant Core 2026.12.2](https://github.com/home-assistant/core/blob/2026.12.2/homeassistant/components/tibber/sensor.py#L871-L915) kan bij een ontbrekend veld de vorige waarde opnieuw melden. Een recente rapporttijd bewijst daarom geen recente meting. Blijf bij uitlezen of een proefplan als je de oorspronkelijke meettijd en volledigheid niet kunt controleren.

De offline tests gebruiken gesimuleerde sensoren en toetsen de omzetting, tijdgrenzen, samenhang en fasecontrole. De werkelijke vertraging van Pulse en de reactie bij verbindingsverlies zijn nog onbekend.

## Wat is nodig voor een veilige proef op drie fasen?

De Pulse-liveberichten leveren geaggregeerde actieve afname en teruglevering,
en mogelijk spanning en stroom per fase. Dat is niet automatisch het
**getekende actieve vermogen per fase**. Spanning maal stroom is schijnbaar
vermogen (VA), niet betrouwbaar het actieve vermogen (W); ook de
geaggregeerde vermogensfactor of het totale huisvermogen lost dat niet op.
Gebruik geen geschatte verdeling over de drie fasen.

Een toekomstige uitleesproef vereist een originele, volledige meting met
een identificeerbare meter, de fysieke accufase, een gemeenschappelijke
bronmeettijd, getekende actieve W (of afzonderlijk gemeten actieve afname
en teruglevering op die fase), V en A. Ontbrekende, herhaalde, vertraagde
en gemengde telegrammen moeten aantoonbaar worden verworpen. Vergelijk
daarnaast met onafhankelijke praktijkmetingen in beide richtingen.
De huidige fysieke blokkade voor niet-gevalideerde meerfasebronnen blijft
ongewijzigd; een offline test of een recente HA-rapporttijd is geen
praktijkbewijs.

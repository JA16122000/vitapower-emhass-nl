# Je energiemaatschappij of prijsbron kiezen

Voor planning en de prijskeuze op het dashboard heb je de aanvullende bestanden uit `Home-Assistant-installatie.zip` nodig. Volg de [installatiehandleiding](installatie.md). De installatiehulp toont welke wijzigingen je zelf in de vermelde bestanden moet overnemen. Laat de hulp ze daarna controleren.

Kies je maatschappij op het dashboard onder **VP energiemaatschappij / prijsbron**. De keuze bepaalt uit welke Home Assistant-entiteit de planner jouw tarieven haalt. Bij een overstap geef je het nieuwe merk een eigen koppeling. Tot die werkt, toont de prijssensor **Koppeling ontbreekt** en levert hij nul kwartieren.

| Jouw contract | Zo verkrijg je de prijzen | Waar stel je het in? |
| --- | --- | --- |
| Zonneplan | De Zonneplan One-integratie publiceert de contractprijs per kwartier. | Het profiel **Zonneplan** is ingevuld. Controleer het sensor-ID. |
| Tibber (EUR) | De optionele adapter leest jouw gekozen woning uit via de standaard Tibber-integratie. | Het profiel **Tibber (EUR)** is ingevuld. Koppel de woning in de adapter. |
| Een ander merk uit de keuzelijst | Koppel een sensor met jouw tarieven, of bereken deze uit je contractvoorwaarden met de optionele beursprijsadapter. | Kies in de wizard de eigen prijssensor of het Nederlandse tariefblad. |
| Een merk dat nog ontbreekt | Beide routes voor andere merken zijn beschikbaar. | Kies **Overige leverancier** en gebruik die naam als profielsleutel. |

Controleer je **contractproduct**, afrekeninterval en inkooptarief in de leveranciersapp en de overeenkomst. Onder één merk kunnen verschillende dynamische producten, oudere contracten of zowel uur- als kwartiercontracten bestaan. De keuzelijst wordt bijgehouden in `vitapower/leveranciers.yaml`. [Marktoverzicht en bronnen](leveranciers.md)

## Zonneplan

1. Installeer de Zonneplan One-integratie en verbind je account. [Zonneplan One voor Home Assistant](https://github.com/fsaris/home-assistant-zonneplan-one)
2. Zoek onder **Ontwikkelaarstools → Toestanden** (op nieuwere versies **Instellingen → Hulpmiddelen → Toestanden**) de entiteit die het huidige **kwartier**tarief geeft. Het standaard-ID is `sensor.zonneplan_current_quarter_hourly_electricity_tariff`.
3. Kies in de wizard **Zonneplan** en selecteer jouw kwartiertariefsensor. Kies **Zonneplan** op het dashboard.
4. Controleer bij `sensor.vp_prices` de attributen `status` en `slots`. De adapter leest per kwartier `start_date`, `end_date` en `price_tax_included.amount`. Zo wordt een ruwe waarde van 3.728.711 omgerekend naar € 0,3728711/kWh. Deze schaal is vergeleken met de actuele waarde van een aangesloten Zonneplan-sensor.

## Tibber

1. Koppel Tibber aan Home Assistant en zoek de huidige stroomprijssensor van de woning waarvan je de accu regelt. De eenheid moet `EUR/kWh` of `€/kWh` zijn. [Tibber-integratie](https://www.home-assistant.io/integrations/tibber/)
2. Open **Hulpmiddelen → Acties** en voer `tibber.get_prices` uit. In het antwoord staat onder `prices` de exacte sleutel voor jouw woning. Controleer dat opeenvolgende `start_time`-waarden vijftien minuten verschillen. [Voorbeeld van het antwoord](https://www.home-assistant.io/actions/tibber.get_prices/)
3. Controleer in de installatiehulp de woningsleutel en de bijbehorende stroomprijssensor. Vul `home_name` en `price_sensor` in `vitapower/tibber.yaml` in. Het pakket `packages/vitapower_tibber.yaml` leest deze gegevens na het laden van de pakketten in.
4. Kies **Tibber (EUR)**. De adapter vraagt bij deze keuze en daarna elk half uur de gepubliceerde prijzen voor vandaag en morgen op. De algemene prijssensor neemt ze binnen een minuut over. Bij een leeg antwoord, verkeerde woningsleutel, onbekende valuta of uurprijzen verschijnt geen geldige reeks.

De adapter vraagt alleen prijzen op als Home Assistant Tibber heeft geladen en het gekozen profiel naar `sensor.vp_tibber_raw` verwijst. Een eigen EUR-sensor kan de valuta aangeven, maar de koppeling met Tibber blijft nodig. Bij een bronwissel worden oude antwoorden verworpen. Na tijdelijk uitvallen van de koppeling volgt bij de volgende halfuurcontrole een nieuwe beoordeling.

De Tibber-adapter is gecontroleerd aan de hand van het antwoordformaat van de standaardintegratie en met gesimuleerde kwartierprijzen. Een praktijktest met een persoonlijk Tibber-contract staat nog open.

### Bestaande pakketten bijwerken

Gebruik je een andere bron zoals Zonneplan? Laat Tibber en Nord Pool dan gerust ongeconfigureerd. Voor de vernieuwde broncontrole moeten de geïnstalleerde pakketten `packages/vitapower_tibber.yaml` en `packages/vitapower_nordpool.yaml` zelf zijn bijgewerkt. Bij handmatige installatie neem je de betreffende bestanden uit `Home-Assistant-installatie.zip` over. Bewaar je persoonlijke gegevens in `vitapower/`. De opdracht `tools/installeren.py --bijwerken` neemt eerder geïnstalleerde adapters automatisch mee en bewaart eigen aanpassingen. Vergelijk een zelf aangepast pakket met de nieuwe versie en neem de broncontrole daarin over.

## Andere leverancier met eigen prijssensor

Open de toestanden in Home Assistant en zoek de bron die de **inkoopprijs van jouw contract** voor vandaag en eventueel morgen bevat. Een sensor die alleen de huidige prijs toont, geeft EMHASS geen vooruitblik. Selecteer in de installatiewizard jouw merk, de eigen prijssensor, de lijst met tarieven en de bijbehorende velden. Neem het profiel over in `vitapower/prijsbronnen.yaml`. Zo kun je voor een contract met uurprijzen bijvoorbeeld het volgende profiel gebruiken. De entiteit en veldnamen hieronder zijn voorbeelden.

```yaml
ANWB Energie:
  entity: sensor.mijn_anwb_contracttarieven
  attribute: prijzen_vandaag
  extra: prijzen_morgen
  start: vanaf
  end: tot
  price: tarief.all_in
  unit: ct/kWh
  interval_minutes: 60
```

Bij deze indeling hoort een bronrij als:

```yaml
vanaf: "2026-02-04T17:00:00+01:00"
tot: "2026-02-04T18:00:00+01:00"
tarief:
  all_in: 32.7
```

De planner krijgt van **17.00 tot 18.00 uur vier kwartieren van elk € 0,327/kWh**. Zo kan hij binnen dat uur rekening houden met het huishoudverbruik, terwijl de inkoopprijs in alle vier de kwartieren gelijk blijft.

Voor een contract met echte kwartierprijzen gebruik je `interval_minutes: 15`. Laat `extra` weg als de volledige prijslijst in één attribuut staat. Standaard verwacht de adapter `attribute: prices`, `start: start`, `end: end`, `price: price` en `unit: EUR/kWh`. Als jouw bron alleen begintijden levert, gebruik je `end: ""`; dan controleert de adapter of de hele reeks aansluit met het ingestelde contractinterval. Ondersteunde prijseenheden zijn `EUR/kWh`, `ct/kWh` en `EUR/MWh`. Alle tijden moeten een UTC-offset bevatten. Laad de gewijzigde configuratie en selecteer je merk op het dashboard.

## Andere leverancier met beursprijs en eigen tariefblad

De optionele [Nederlandse beursprijsadapter](../optional/vitapower_nordpool.yaml) kan `sensor.vp_contracttarief` voeden als jouw prijsformule bij de adapter past. Configureer je contractgegevens in de adapter en bevestig de formule aan de hand van je eigen tariefblad. Een kale beursprijs mist contractuele opslagen en belastingen. Controleer meerdere eindprijzen met je leveranciersapp, ook een negatieve prijs als die beschikbaar is.

Kies daarna je leverancier op het dashboard. Zonder expliciet gekoppelde prijssensor wordt de berekende prijs automatisch gebruikt als de merknaam en de valuta overeenkomen en het tariefblad een geldig uur- of kwartiertarief voor vandaag oplevert. De afrekenperiode komt uit het tariefblad. Een expliciet ingevuld profiel in `vitapower/prijsbronnen.yaml` krijgt voorrang. Voor een contract met dynamische toeslagen of een andere tariefgrondslag kun je daar een eigen sensor met het werkelijk gefactureerde tarief koppelen. [Beursprijsadapter instellen](marktcontract.md)

## Controle en foutzoeken

De attributen `source`, `source_entity` en `interval_minutes` laten zien welke leverancier, bron en interval gekozen zijn. De toestand van `sensor.vp_prices` toont het aantal kwartieren in de gepubliceerde lijst. Onder `slots` staan de gesorteerde kwartieren in UTC met `start`, `end` en `price` in EUR/kWh. In Nederland heeft een complete kalenderdag normaal 96 kwartieren, bij het ingaan van de zomertijd 92 en bij het ingaan van de wintertijd 100. Prijzen van morgen verschijnen zodra jouw bron ze publiceert.

Na middernacht kan de lijst tijdelijk **gisteren en vandaag** bevatten. Dat gebeurt alleen als de volledige nieuwe dag exact gelijk blijft en uitsluitend de vorige dag uit de aangeleverde reeks verdwijnt. Zodra er nieuwe prijzen komen, ververst VitaPower de lijst. Een eigen automatisering die wil weten of morgen beschikbaar is, moet de lokale datum van `start` controleren. Aan het aantal kwartieren alleen kun je dat niet zien.

- **0 kwartieren** — open het attribuut `status` voor de reden. Controleer eerst of de gekozen bron beschikbaar is en of het lijstattribuut bestaat.
- **Dubbel tijdstip of verkeerde intervalduur** — controleer of vandaag en morgen overlappen, of je profiel 15 dan wel 60 minuten verwacht en of de UTC-offset bij een klokwissel beschikbaar blijft.
- **Onvolledige dag** — bij expliciete eindtijden blijven gaten zichtbaar. De planner beoordeelt de dagdekking. Er worden geen prijzen ingevuld voor ontbrekende kwartieren.
- **Positieve én negatieve tarieven** — beide worden ongewijzigd van jouw bron overgenomen nadat de eenheid is omgerekend.

# Het VitaPower-dashboard

Kies tijdens het instellen **Meekijken met een statusdashboard** voor een zijbalkpagina met de checklist en de beschikbare metingen van een al gekoppelde lokale VitaPower-driver. **Planning en lokale sturing voorbereiden** levert het uitgebreide dashboard met prijs- en plangrafiek, vier bedieningsknoppen, drie meters, dagtellers en prijsbron. Na de configuratiecontrole en een Core-herstart open je **VitaPower** in de zijbalk. Beide routes gebruiken `/vitapower-accu` op je eigen Home Assistant. Stap je later over op planning, dan blijft die plek gelijk. [Installatiehandleiding](installatie.md)

Wil je ook een kaart op je eigen dashboard, bijvoorbeeld de vier knoppen onder je bestaande stroomprijsgrafiek? Kies hieronder een kaart en volg de stappen voor het plakken. Het statusdashboard gebruikt alleen ingebouwde kaarten. De kaarten voor planning en bediening gebruiken de entiteiten uit de plannen- en regelpakketten.

| Wat wil je zien? | Wat voeg je toe? |
|---|---|
| Met één druk een stand kiezen | [Vier bedieningsknoppen](#vier-bedieningsknoppen) |
| Hulp bij een ontbrekend onderdeel | [Installatiecontrole](#installatiecontrole) |
| Accupercentage, netvermogen en accuvermogen | [Drie meters](#drie-meters) |
| Hoeveel energie de accu vandaag opnam en afgaf | [Dagtellers](#dagtellers) |
| Gekozen stand, leverancier, advies en terugmelding | [Prijsbron en actieve stand](#prijsbron-en-actieve-stand) |
| De prijs met de geplande laad- en ontlaadkwartieren | [Planningsgrafiek](#planningsgrafiek) |

## Een blok op je eigen dashboard plakken

1. Open je eigen dashboard en kies het **tabblad** waar je de kaart wilt. Klik rechtsboven op het **potlood**. Heb je alleen een automatisch opgebouwd dashboard, maak dan via **Instellingen → Dashboards → Dashboard toevoegen → Nieuw dashboard vanaf nul** een eigen dashboard. Je kunt dat bijvoorbeeld *Thuisaccu* noemen.
2. Gebruik je **Secties**? Klik op **+ Kaart toevoegen** in de gewenste **handmatige sectie**. Je kunt ook een nieuwe handmatige sectie maken. Bij een **Masonry**-weergave kies je **Kaart toevoegen** op het tabblad zelf.
3. Zoek in de kaartkiezer naar **Handmatig** (*Manual*), open de code-editor en vervang de voorbeeldtekst door **één volledig YAML-blok** hieronder. De eerste regel begint met `type:`.
4. Klik op **Opslaan**. Bij **Secties** kun je de kaart in bewerkmodus vasthouden en naar de gewenste positie slepen. Bij **Masonry** verdeelt Home Assistant kaarten over kolommen op basis van beschikbare ruimte. Voor een vaste volgorde op mobiel én desktop kun je meerdere kaarten samen in één **Verticale stapel** zetten en de volgorde binnen die stapel kiezen.
5. Herhaal dit voor andere kaarten en sluit af met **Gereed**. Voor de knoppen, de status en de meters volstaan de ingebouwde Home Assistant-kaarten. Alleen de planningsgrafiek heeft een extra lokale JavaScript-module nodig.

Dezelfde blokken staan als losse bestanden in `dashboard/kaarten/`, bijvoorbeeld [bediening.yaml](../dashboard/kaarten/bediening.yaml). In een zelfgeschreven YAML-dashboard plaats je een blok als lijstitem onder `cards:` van het gekozen tabblad of de gekozen sectie. [Kaarten](https://www.home-assistant.io/dashboards/cards/) · [Secties en slepen](https://www.home-assistant.io/dashboards/sections/) · [Masonry en kolommen](https://www.home-assistant.io/dashboards/masonry/)

## Vier bedieningsknoppen

De knoppen kiezen een stand op `input_select.vp_mode`. **Automatisch** hervat het plan. **Geforceerd laden** vraagt direct laadvermogen binnen je ingestelde limieten. **Ontladen** volgt de actuele netafname. **Stand-by** vraagt nul watt zolang de fysieke regeling actief is. De gekozen stand zie je op de kaart *Prijsbron en actieve stand*. Met de fysieke hoofdschakelaar uit kun je de knoppen in proefbedrijf gebruiken.

```yaml
type: grid
title: Accubediening
columns: 2
square: false
cards:
  - type: button
    name: Automatisch
    icon: mdi:calendar-clock
    tap_action:
      action: perform-action
      perform_action: input_select.select_option
      target: {entity_id: input_select.vp_mode}
      data: {option: Automatisch}
  - type: button
    name: Laden
    icon: mdi:battery-charging
    tap_action:
      action: perform-action
      perform_action: input_select.select_option
      target: {entity_id: input_select.vp_mode}
      data: {option: Laden}
  - type: button
    name: Ontladen
    icon: mdi:home-lightning-bolt
    tap_action:
      action: perform-action
      perform_action: input_select.select_option
      target: {entity_id: input_select.vp_mode}
      data: {option: Ontladen}
  - type: button
    name: Rust
    icon: mdi:pause-circle-outline
    tap_action:
      action: perform-action
      perform_action: input_select.select_option
      target: {entity_id: input_select.vp_mode}
      data: {option: Stand-by}
  - type: button
    name: Verkopen
    icon: mdi:transmission-tower-export
    tap_action:
      action: perform-action
      perform_action: script.vp_netexport_kwartier
      confirmation:
        text: Is het koken klaar? Verkoop het beschikbare overschot tot het einde van dit kwartier.
```

## Installatiecontrole

Bij een nieuwe installatie is dit een handige eerste kaart. Ze toont de uitkomst van de installatiehulp en de eerstvolgende stap, bijvoorbeeld een ontbrekende integratie koppelen.

```yaml
type: markdown
title: Installatiecontrole
entity_id: sensor.vp_installatiestatus
content: |-
  {% set sensor = 'sensor.vp_installatiestatus' %}
  {% if has_value(sensor) %}
  **{{ states(sensor) | capitalize }}**  
  {{ state_attr(sensor, 'summary') or '' }}

  {{ state_attr(sensor, 'next_step') or '' }}
  {% if state_attr(sensor, 'next_url') %}
  [Verder met {{ state_attr(sensor, 'next_title') }}]({{ state_attr(sensor, 'next_url') }})
  {% endif %}
  {% else %}
  Open **Instellingen → Apparaten & diensten** en voeg de VitaPower-installatiehulp toe of controleer de bestaande koppeling.
  {% endif %}
```

## Drie meters

De accu toont zijn lading in procenten. Bij netvermogen betekent positief afname en bij het gemeten AC-vermogen van de accu betekent positief ontladen. De voorbeeldschalen kun je voor je eigen aansluiting aanpassen.

```yaml
type: vertical-stack
cards:
  - type: gauge
    entity: sensor.vp_soc
    name: Acculading
    min: 0
    max: 100
    needle: true
    severity: {red: 0, yellow: 15, green: 40}
  - type: grid
    columns: 2
    square: false
    cards:
      - type: gauge
        entity: sensor.vp_grid_power
        name: Net (+ afname)
        min: -6000
        max: 6000
        needle: true
      - type: gauge
        entity: sensor.vp_battery_power
        name: Accu (+ ontladen)
        min: -3680
        max: 3680
        needle: true
```

## Dagtellers

Met de driver op basis van 0.4.0 verschijnt de dagenergie van de in de wizard gekozen accu. De kaart zoekt de entiteiten via de installatiehulp, ook bij een hernoemde accu. Tijdens de eerste installatiedag telt de driver vanaf het moment van toevoegen. Daarna begint hij om lokale middernacht een nieuwe dag. De meting aan de AC-zijde telt zowel netstroom als zonnestroom en omvat omzettingsverliezen. Voor een eurobedrag heb je ook de netimport per tariefperiode nodig.

```yaml
type: markdown
title: Accu vandaag
content: |-
  {% set meters = state_attr('sensor.vp_installatiestatus', 'daily_energy') or {} %}
  {% for key, label in [('charged_ac','Geladen (AC)'), ('discharged','Ontladen')] %}
  {% set id = meters.get(key) if meters is mapping else none %}
  {% if id is string and is_number(states(id)) and state_attr(id, 'unit_of_measurement') == 'kWh' %}
  **{{ label }}** · {{ ('%.2f' | format(states(id) | float)) | replace('.', ',') }} kWh
  {% else %}
  **{{ label }}** · geen meting
  {% endif %}

  {% endfor %}
```

## Prijsbron en actieve stand

Kies het merk op je contract of **Overige leverancier**. Hier zie je ook de gekozen accustand, toestemming voor fysieke sturing en het verschil tussen gevraagd en bevestigd vermogen. De hoofdschakelaar staat als alleen-lezen status op deze kaart. Voor de eerste inschakeling staan de stappen in de [hardwarehandleiding](hardware.md). [Prijsbron koppelen](prijzen.md)

```yaml
type: entities
title: Prijsbron en regeling
show_header_toggle: false
entities:
  - entity: input_select.vp_mode
    name: Gekozen accustand
  - entity: input_select.vp_strategy
    name: Planningsstrategie
  - entity: input_select.vp_netverkoop
    name: Netverkoop met bevestigd accutarief
  - entity: input_button.vp_koken_klaar
    name: Koken klaar voor vandaag
  - entity: input_text.vp_kookstatus
    name: Kooksensor (optioneel, binary_sensor)
  - entity: input_number.vp_avondbuffer_kwh
    name: Extra reserve boven verwacht verbruik
  - entity: input_select.vp_price_source
    name: Energiemaatschappij / prijsbron
  - type: simple-entity
    entity: input_boolean.vp_control_enabled
    name: Fysieke accusturing ingeschakeld
    tap_action: {action: none}
    hold_action: {action: none}
    double_tap_action: {action: none}
  - type: conditional
    conditions:
      - condition: state
        entity: sensor.vp_control_advice
        state_not: [unknown, unavailable]
    row:
      entity: sensor.vp_control_advice
      name: Gevraagd vermogen (+ laden)
  - entity: sensor.vp_confirmed_setpoint
    name: Bevestigd setpoint (+ laden)
```

## Planningsgrafiek

De begeleide installatie laadt de meegeleverde grafiekmodule. De kaart toont de inkoopprijs en daaronder de laad- en ontlaadstroken voor vandaag en morgen.

```yaml
type: custom:vitapower-plan-card
prices: sensor.vp_prices
plan: sensor.vp_plan
```

### Als de grafiek ontbreekt

Het uitgebreide dashboard gebruikt `/local/vitapower-plan-card.js`. De begeleide installatie plaatst de module en registreert haar bij `frontend.extra_module_url`. Na de configuratiecontrole en een Core-herstart kun je dezelfde kaart ook op je eigen dashboard plaatsen.

Verschijnt *Custom element doesn't exist: vitapower-plan-card*? Herlaad het dashboard in de browser of companion-app. Open vervolgens het modulepad op je eigen Home Assistant-adres. Bij een 404 open je **Opnieuw configureren** in de VitaPower-installatiehulp en controleer je de plaatsing van de begeleide installatie. Gebruik je alleen het statusdashboard, dan kun je via diezelfde wizard overstappen op de volledige installatie.

### Wat betekenen de stroken?

De blauwe traplijn toont de inkoopprijs. **Groen** geeft gepland laden aan en **geel** gepland ontladen. De breedte is de tijdsduur. Tik op een kwartier of gebruik de schuifregelaar om de prijs, prijsband en het verwachte vermogen te zien. Het detail noemt ook kwartieren met 0 W en kwartieren waarvoor het plan nog ontbreekt. Ontbrekende prijzen onderbreken de lijn.

**Vandaag** en **Morgen** volgen de ingestelde tijdzone, inclusief de overgang tussen zomer- en wintertijd. Bij een verlopen plan of wijziging van leverancier wacht de kaart op een geldig plan. De stroken blijven de planning weergeven als je handmatig een stand kiest. Het werkelijke laad- of ontlaadvermogen lees je af op de accumeter. In de dure band kan het vermogen schommelen als de huisvraag verandert.

# AlphaESS VitaPower met Home Assistant en EMHASS

Plan het laden van je VitaPower in goedkope kwartieren. Tijdens dure kwartieren kan de accu het gemeten huisverbruik volgen. Het dashboard laat zien wat EMHASS plant, wat de accu werkelijk doet en hoeveel vermogen er nog door je P1-meter gaat.

**Voor Home Assistant 2026.11.3 of hoger en één AlphaESS VitaPower 3600 AC op één bemeten netfase.** De installatiehulp en het dashboard kun je alvast bekijken. Om de accu te laten reageren, koppel je later je eigen meter, prijsbron, EMHASS en lokale accudriver. [Benodigdheden](docs/vereisten.md)

## Installeren via de Marktplaats

1. Open de **Marktplaats** van je eigen Home Assistant via de knop hieronder. Kies je eigen Home Assistant-adres als daarom wordt gevraagd. Voeg deze repository toe. Bij de eerste keer koppelt de Marktplaats je eigen GitHub-account.
2. Open de projectpagina in de Marktplaats en kies **Installeren**. Kies voor deze bèta zo nodig de optie **Pre-release**.
3. Open **VitaPower installatiehulp** via de tweede link hieronder. Kies **Meekijken met een statusdashboard** om in de zijbalk te beginnen. Kies **Planning en lokale sturing voorbereiden** voor de prijsplanning, de pakketten en het volledige dashboard. De wizard toont de voorgestelde bestanden voor je bevestigt. De fysieke accubediening begint uit.

[![Open de VitaPower-repository in de Marktplaats](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=JA16122000&repository=vitapower-emhass-nl&category=integration)

**[VitaPower installatiehulp openen](https://my.home-assistant.io/redirect/config_flow_start/?domain=vitapower_setup)** · [Installatie stap voor stap](docs/installatie.md) · [Een eerdere versie bijwerken](docs/bijwerken.md)

Je vindt de Marktplaats sinds Home Assistant 2026.11 onder **Instellingen → Marktplaats**. Gebruik je de menu’s, kies dan **Toevoegen via link** en plak `https://github.com/JA16122000/vitapower-emhass-nl`. Kies als type **Integratie**. Gebruik de directe link zolang het project nog niet via de algemene catalogus te vinden is. [Home Assistant over de Marktplaats](https://www.home-assistant.io/integrations/marketplace/)

## Wat zie je op het dashboard?

| Onderdeel | Waar dient het voor? |
|---|---|
| Installatiecontrole | Laat zien welke koppeling of meting je nog moet invullen. |
| [Prijsgrafiek en planning](docs/dashboard.md) | De blauwe lijn toont je inkoopprijs. Groen is gepland laden en geel is gepland ontladen. |
| [P1, accuvermogen en dagtellers](docs/hardware.md) | Vergelijk het plan met netafname, lading en de werkelijk verplaatste energie. |
| [Leverancier of eigen prijsbron](docs/prijzen.md) | Koppel Zonneplan, Tibber, een eigen all-in-prijsreeks of je Nederlandse [tariefblad](docs/marktcontract.md). |
| [Kwartierplanning](docs/planner.md) | Laat EMHASS rekenen met je verbruik, zon, capaciteit en het verloop van de tarieven. |

## Wanneer doet de accu wat?

In **Automatisch** kijkt de regeling eerst in welke prijsband het huidige kwartier valt. In de goedkope band kan de planner netstroom inkopen. In de middenband kan de accu een werkelijk gemeten zonneoverschot opnemen. In de dure band regelt de accu richting nul op de meter zolang er voldoende lading en vermogen beschikbaar is. Als tijdens het koken de huishoudvraag toeneemt, kan de fysieke ontlading daardoor hoger uitvallen dan het getal uit het kwartierplan.

**Laden** vraagt direct laadvermogen binnen de ingestelde grenzen. **Ontladen** volgt de actuele netafname. **Stand-by** vraagt bij ingeschakelde fysieke bediening nul watt. De **hoofdschakelaar voor fysieke bediening** bepaalt of dit pakket de accu mag aansturen. Het vrijgeven van de bediening aan de VitaPower en het vasthouden van nul watt zijn twee verschillende handelingen.

## Bereik van deze uitgave

Versie **0.4.0b1** is een zelfstandige bèta, gebaseerd op een werkende referentieregeling voor de **VitaPower 3600 AC met 8 kWh op één fase**. Individuele verbruiksmeters, accucapaciteit en installatiegrenzen worden lokaal gekoppeld. Schakel bij een bestaande accuregeling pas over wanneer de proef is afgerond en de andere regelaar de bediening heeft vrijgegeven. De lokale installatiehulp begeleidt de koppeling aan je eigen Home Assistant-entiteiten.

De [MIT-licentie](LICENSE) geldt voor de eigen pakketcode. De gebundelde, aangepaste Modbus-driver en de daarin opgenomen bronnen hebben afzonderlijke licenties en naamsvermeldingen. Zie [driver en licenties](docs/driver.md). Home Assistant, EMHASS en je prijsintegratie installeer je apart. [Home Assistant-pakketten](https://www.home-assistant.io/docs/configuration/packages/) · [EMHASS](https://emhass.readthedocs.io/en/latest/) · [Modbus-integratie](https://github.com/onsmam/HA-Alphaess-vitapower)

## Controles

De [testinstructies en verificatiestatus](docs/testen.md) beschrijven wat al is nagekeken, welke controles in GitHub Actions kunnen draaien en hoe je thuis de eerste proef uitvoert.

## Vier knoppen op een eigen dashboard

Het volledige VitaPower-dashboard bevat deze knoppen al. Wil je ze ook op een bestaand dashboard? Open de bewerkstand en kies **Kaart toevoegen → Handmatig**. Plak het onderstaande blok en sla de kaart op. [Andere dashboardkaarten](docs/dashboard.md)

<details>
<summary>Toon YAML voor de vier bedieningsknoppen</summary>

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
    name: Geforceerd laden
    icon: mdi:battery-charging
    tap_action:
      action: perform-action
      perform_action: input_select.select_option
      target: {entity_id: input_select.vp_mode}
      data: {option: Laden}
  - type: button
    name: Ontladen (nul op de meter)
    icon: mdi:home-lightning-bolt
    tap_action:
      action: perform-action
      perform_action: input_select.select_option
      target: {entity_id: input_select.vp_mode}
      data: {option: Ontladen}
  - type: button
    name: Stand-by
    icon: mdi:pause-circle-outline
    tap_action:
      action: perform-action
      perform_action: input_select.select_option
      target: {entity_id: input_select.vp_mode}
      data: {option: Stand-by}
```

</details>

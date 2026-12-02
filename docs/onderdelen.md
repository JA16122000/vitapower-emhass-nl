# Onderdelen koppelen

De installatiecheck in de VitaPower-installatiehulp toont welke meting of koppeling nog ontbreekt. Kies **Open** voor de bijbehorende stap. Ga na het instellen terug naar **Instellingen → Apparaten & diensten → VitaPower installatiehulp → Opnieuw configureren** om je metingen te selecteren. Voor het statusdashboard kun je meteen met de beschikbare VitaPower-metingen beginnen.

## P1-meter

Gebruik de lezer die al op de P1-poort van je slimme meter is aangesloten. Zie je de meetwaarden al in Home Assistant? Kies de bestaande sensoren bij **Meetbronnen** in de VitaPower-installatiehulp. Voor de fysieke regeling heb je netvermogen, spanning en stroom van de accufase nodig.

| Jouw meter | Wat kun je doen? |
|---|---|
| HomeWizard P1 | [Open de HomeWizard-koppeling](https://my.home-assistant.io/redirect/config_flow_start/?domain=homewizard). De [HomeWizard-handleiding](https://www.home-assistant.io/integrations/homewizard/) legt uit hoe je lokale toegang inschakelt. |
| Een DSMR-meter met een geschikte USB- of netwerklezer | [Open DSMR Slimme Meter](https://my.home-assistant.io/redirect/config_flow_start/?domain=dsmr). Kies de verbinding en het metertype voor jouw lezer. [DSMR-handleiding](https://www.home-assistant.io/integrations/dsmr/) |
| Een andere lezer | Open de integratie die bij je lezer hoort. Zodra de meetwaarden beschikbaar zijn, kun je ze selecteren in de VitaPower-installatiehulp. |

## Tarief en zonnepanelen

Kies de prijsbron van je eigen contract. Voor Tibber opent de installatiecheck de Tibber-koppeling. Voor het Nederlandse tariefblad kun je Nord Pool toevoegen en de kosten uit je eigen contract invullen. Zonneplan One kun je via de Marktplaats toevoegen. Een bestaande sensor met je volledige tariefreeks kun je direct selecteren. Gebruik je Solcast, volg dan de stappen voor je [account, dak en API-sleutel](start.md). Heb je Forecast.Solar gekozen, stel dan je eigen panelen in. Bij een eigen prognose of **Geen zonnepanelen** kun je die stap overslaan.

## EMHASS

Voor het maken van een kwartierplan is een werkende EMHASS-server nodig. Als je er al een gebruikt, vul dan het serveradres en je eigen tokens in bij **EMHASS en prognoses**. De VitaPower-installatiehulp gebruikt een geslaagde berekening om de verbinding te bevestigen. Ontbrekende tokens geven alleen aan dat de koppeling nog moet worden afgemaakt.

- **Home Assistant OS**. Kies in de VitaPower-installatiehulp voor de optionele installatie van EMHASS. Bevestig het toevoegen van de officiële EMHASS-appbron en de installatie van de app. Open de app om je instellingen te controleren en haar te starten. Gebruik je al EMHASS op een andere computer, koppel dan die server.
- **Via het Apps-menu**. [Voeg de EMHASS-app-repository toe](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fdavidusb-geek%2Femhass-add-on) en [open de EMHASS-app](https://my.home-assistant.io/redirect/supervisor_addon/?addon=5b918bf2_emhass). Kies **Installeren**, daarna **Starten** en volg de [stappen voor de kwartierplanner](planner.md).
- **Home Assistant Container**. Verbind een bestaande EMHASS-server of richt EMHASS als aparte dienst in met de [installatiehandleiding van EMHASS](https://emhass.readthedocs.io/en/stable/installation_methods.html).

Je bevestigt de installatie van een app of een externe koppeling in het eigen Home Assistant-scherm. Bij een leveranciersaccount voltooi je daar ook de aanmelding.

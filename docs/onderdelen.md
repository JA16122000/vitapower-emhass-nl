# Onderdelen koppelen

De installatiecheck in de VitaPower-installatiehulp toont welke meting of koppeling nog ontbreekt. Kies **Open** voor de bijbehorende stap. Ga na het instellen terug naar **Instellingen → Apparaten & diensten → VitaPower installatiehulp → Opnieuw configureren** om je metingen te selecteren. Voor het statusdashboard kun je meteen met de beschikbare VitaPower-metingen beginnen.

## P1-meter

Gebruik de lezer die al op de P1-poort van je slimme meter is aangesloten. Zie je de meetwaarden al in Home Assistant? Kies de bestaande sensoren bij **Meetbronnen** in de VitaPower-installatiehulp. Voor de fysieke regeling heb je netvermogen, spanning en stroom van de accufase nodig.

| Jouw meter | Wat kun je doen? |
|---|---|
| HomeWizard P1 | [Open de HomeWizard-koppeling](https://my.home-assistant.io/redirect/config_flow_start/?domain=homewizard). De [HomeWizard-handleiding](https://www.home-assistant.io/integrations/homewizard/) legt uit hoe je lokale toegang inschakelt. |
| Een DSMR-meter met een geschikte USB- of netwerklezer | [Open DSMR Slimme Meter](https://my.home-assistant.io/redirect/config_flow_start/?domain=dsmr). Kies de verbinding en het metertype voor jouw lezer. [DSMR-handleiding](https://www.home-assistant.io/integrations/dsmr/) |
| Een andere lezer | Open de integratie die bij je lezer hoort. Zodra de meetwaarden beschikbaar zijn, kun je ze selecteren in de VitaPower-installatiehulp. |

### P1 meldt steeds een afwijkende samenhang

Voor de sturing moeten netvermogen, stroom en spanning bij dezelfde accufase en hetzelfde meetmoment horen. Eén gelijktijdig opgehaalde API-respons bewijst niet dat alle velden op hetzelfde moment zijn gemeten of bijgewerkt. Bij één geteste éénfase-installatie liep het totale vermogen één meting achter op het L1-vermogen, terwijl de L1-stroom en -spanning wel bij dat L1-vermogen pasten. Waar die vertraging ontstond is daarmee nog niet vastgesteld; dit is geen algemene uitspraak over HomeWizard of slimme meters.

Vanaf **0.5.0b28** stelt de wizard voor een bevestigde éénfase-installatie bij voorkeur de originele, beschikbare L1-kanalen van één HomeWizard P1 voor. Ook hernoemde sensoren worden herkend. De wizard combineert geen delen van verschillende meters en kiest niet tussen meerdere complete meters. Bestaande eigen bronkeuzes blijven behouden.

Ontbreken de stroom- of spanningssensoren in de keuzelijst? Die kunnen bij de HomeWizard-koppeling standaard uitgeschakeld zijn. Open je P1-apparaat onder **Instellingen → Apparaten & diensten → HomeWizard**, toon de uitgeschakelde entiteiten en schakel de stroom- en spanningsmeting van de juiste fase in. Ga daarna terug naar Meetbronnen.

Krijg je deze melding op een bestaande installatie? Open **VitaPower installatiehulp → Opnieuw configureren → Meetbronnen** en controleer vermogen, stroom en spanning van dezelfde accufase. Bij één fase hebben de drie L1-kanalen de voorkeur. Controleer bij eigen REST-sensoren ook welke JSON-velden ze lezen: bijvoorbeeld `active_power_l1_w`, `active_voltage_l1_v` en `active_current_l1_a`. Gebruik deze L1-keuze alleen voor de bevestigde éénfaseaansluiting of de bevestigde accufase L1. Bij een driefasenaansluiting blijft de gekozen accufase L1/L2/L3 bepalend.

De update herschrijft geen eigen REST-configuratie en wijzigt geen geselecteerde meetbron zonder de wizardbevestiging. De fysieke sturing blijft wachten bij verouderde, ongeldige of onderling onmogelijke waarden. Maak die controle niet ruimer om een bronprobleem te verbergen. Een meetinterval van één seconde betekent bovendien niet dat de accu iedere verbruiksverandering binnen één seconde kan compenseren.

Je kunt de API-velden vergelijken met het [oorspronkelijke P1-telegram](https://api-documentation.homewizard.com/docs/v1/telegram/). Dat kan helpen onderscheid te maken tussen de slimme meter en de verwerking door de P1-lezer. Gebruik voor die vergelijking ook de telegramtijd; twee opeenvolgende HTTP-verzoeken kunnen een telegramgrens passeren. De [HomeWizard-kanaalbeschrijving](https://api-documentation.homewizard.com/docs/v1/measurement/) beschrijft de afzonderlijke meetvelden.

## Tarief en zonnepanelen

Kies de prijsbron van je eigen contract. Voor Tibber opent de installatiecheck de Tibber-koppeling. Voor het Nederlandse tariefblad kun je Nord Pool toevoegen en de kosten uit je eigen contract invullen. Zonneplan One kun je via de Marktplaats toevoegen. Een bestaande sensor met je volledige tariefreeks kun je direct selecteren. Gebruik je Solcast, volg dan de stappen voor je [account, dak en API-sleutel](start.md). Heb je Forecast.Solar gekozen, stel dan je eigen panelen in. Bij een eigen prognose of **Geen zonnepanelen** kun je die stap overslaan.

## EMHASS

Voor het maken van een kwartierplan is een werkende EMHASS-server nodig. Als je er al een gebruikt, vul dan het serveradres en je eigen tokens in bij **EMHASS en prognoses**. De VitaPower-installatiehulp gebruikt een geslaagde berekening om de verbinding te bevestigen. Ontbrekende tokens geven alleen aan dat de koppeling nog moet worden afgemaakt.

- **Home Assistant OS**. Kies in de VitaPower-installatiehulp voor de optionele installatie van EMHASS. Bevestig het toevoegen van de officiële EMHASS-appbron en de installatie van de app. Open de app om je instellingen te controleren en haar te starten. Gebruik je al EMHASS op een andere computer, koppel dan die server.
- **Via het Apps-menu**. [Voeg de EMHASS-app-repository toe](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fdavidusb-geek%2Femhass-add-on) en [open de EMHASS-app](https://my.home-assistant.io/redirect/supervisor_addon/?addon=5b918bf2_emhass). Kies **Installeren**, daarna **Starten** en volg de [stappen voor de kwartierplanner](planner.md).
- **Home Assistant Container**. Verbind een bestaande EMHASS-server of richt EMHASS als aparte dienst in met de [installatiehandleiding van EMHASS](https://emhass.readthedocs.io/en/stable/installation_methods.html).

Je bevestigt de installatie van een app of een externe koppeling in het eigen Home Assistant-scherm. Bij een leveranciersaccount voltooi je daar ook de aanmelding.

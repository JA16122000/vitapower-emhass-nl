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

### Een korte onderbreking terugzoeken

Open de geschiedenis van **VP P1 status** (`sensor.vp_p1_status`). De sensor toont `ok` bij een bruikbare set. Tijdens een onderbreking vermeldt hij welke waarde ontbreekt of waarom de metingen niet samen bruikbaar zijn. W staat voor netvermogen, V voor spanning en A voor stroom.

Vanaf 0.6.12 kan de regeling al vóór de volgende secondecontrole reageren als alle drie de gekoppelde bronsensoren tegelijk geen getal meer leveren. Bekijk bij de melding het attribuut `source_loss`. De waarde `true` wijst op gezamenlijk verlies van de drie bronwaarden. De oorzaak kan nog steeds bij de meter, de verbinding of de verwerking in Home Assistant liggen. Bij `false` kan een afzonderlijke waarde nog ontbreken of verouderd zijn. Controleer daarom ook de status zelf. Zonder geldige P1-metingen geeft de regeling de externe sturing vrij.

| Melding | Wat te controleren |
|---|---|
| W, V of A ontbreekt | Is de betreffende bronsensor beschikbaar en numeriek? Controleer bij eigen REST-sensoren ook het logboek op time-outs. |
| Brontijd ongeldig | Controleer wanneer de bronsensor voor het laatst aan Home Assistant rapporteerde. Dit tijdstip hoeft niet samen te vallen met het fysieke meetmoment. |
| HA-tijd ongeldig | Controleer of de bijbehorende VP-sensor recent aan Home Assistant rapporteerde. |
| W/V/A meer dan 0,6 s uiteen | Kies drie metingen uit hetzelfde telegram en van dezelfde accufase. |
| Spanning, stroom of samenhang ongeldig | Controleer de eenheden en fasekeuze. De regeling wacht bij een spanning buiten 207–253 V of bij een onmogelijke combinatie van vermogen, spanning en stroom. |

Bij **VitaPower NL** controleert de installatiehulp vanaf 0.6.6 dezelfde maximale leeftijd van vijf seconden voor de bron en de VP-sensor als de driver. Bij de eerdere driver geldt tien seconden voor de bron.

Tijdens een onderbreking let de regeling extra op de drie gekoppelde bronnen. Zodra alle drie een nieuwe numerieke waarde binnen één meetvenster melden, kan Home Assistant de set meteen verwerken. De gewone controle per seconde blijft actief, ook voor gelijkblijvende waarden. De regeling vraagt de meter hierbij niet vaker uit. Bij herstel voert ze alle gebruikelijke controles opnieuw uit. Tijdens een regelpauze blijft ook de wachttijd gelden.

## Laadpaalvoorrang

Deze optie staat standaard uit. Je gebruikt haar met de lokale sturing van VitaPower NL. De laadpaal houdt zijn eigen beveiliging en dynamische stroombegrenzing. VitaPower leest alleen mee en begrenst de opdracht aan de thuisaccu. Tijdens een uitval van Home Assistant, een veiligheidsstop of verlies van externe sturing kan de omvormer zelfstandig werken.

### Controleer eerst de twee bronnen

- Gebruik een binaire sensor voor de **hele laadsessie**. De sensor moet aan blijven als de auto tijdelijk minder of helemaal geen stroom krijgt. Een signaal dat alleen aangeeft of de kabel is aangesloten of het vermogen boven nul ligt, is ongeschikt.
- Kies een sensor die het werkelijke AC-laadvermogen van de auto **op de accufase** positief in W of kW meldt. Bij een accu op L3 kies je dus het autovermogen op L3. Gebruik geen totaal van drie fasen, geschat derde deel, stroomlimiet of P1-netvermogen. Kun je deze twee signalen niet betrouwbaar meten, laat de optie dan uit.
- Beide sensoren moeten ook bij stilstand minstens elke minuut rapporteren. Voor gelijktijdig laden moet het vermogensrapport maximaal vijf seconden oud zijn en hoogstens twee seconden van het P1-meetmoment af liggen. Home Assistant gebruikt het laatste rapport van de sensor. Kies actuele lokale metingen en controleer dat een storing aan de bron ook echt als storing wordt doorgegeven.

### Instellen

1. Zet de fysieke sturing uit en wacht tot de accu is vrijgegeven. Kies **Instellingen → Apparaten en diensten → VitaPower installatiehulp → Opnieuw configureren → Laadpaalvoorrang instellen**. Bij de eerste installatie staat **Laadpaal voorrang geven** bij de lokale accubediening.
2. Selecteer de twee bronnen. Controleer de fase, de maximale stroom die de laadpaal op die fase mag vragen en de gewenste marge onder de hoofdzekering. Neem de waarden van je eigen installatie over. Houd de bestaande strengere grenzen aan.
3. Sla op, controleer de gegevens en kies **Automatisch** als je de normale planning wilt volgen. Controleer na het inschakelen van de fysieke sturing de melding bij **Accubediening** en het werkelijke vermogen. Sluit een eerdere automatisering die tegelijk de accustand wijzigt uit.

### Tijdens de laadsessie

De regeling blokkeert ontladen, verkoop en piekopvang. Een lopende tijdelijke opdracht stopt definitief. De thuisaccu mag alleen laden bij een actueel positief automatisch laadplan, binnen alle bestaande grenzen. De regeling reserveert ruimte voor het deel van de maximale laadstroom dat de auto nog niet gebruikt. Extra laadruimte door een hoger gemeten autovermogen of een lager huisverbruik telt pas mee na minstens drie seconden met nieuwe meetwaarden. Minder ruimte geldt direct bij de volgende controle.

Rekenvoorbeeld bij 230 V op L3, een hoofdzekering van 25 A, een marge van 3 A en een laadpaal van 16 A. Zonder andere belasting of opwek blijft hoogstens 6 A over, ongeveer 1.380 W. Als de auto tijdelijk 10 A gebruikt, blijft de overige 6 A voor de auto gereserveerd. De accu kan dus niet de vrijgekomen ruimte innemen. Zonneproductie op die fase kan extra ruimte geven. Het werkelijke laadvermogen kan lager zijn door de planning, meetmarges en overige grenzen.

Bij tegenstrijdige, ontbrekende of verouderde laadpaalgegevens vraagt de regeling 0 W, zolang sturing veilig mogelijk is. Bestaande veiligheidsstops houden voorrang. Voor hervatting moet de sessie ten minste 30 seconden uit zijn met maximaal 10 W gemeten autovermogen. Bij het starten van de regeling geldt dezelfde wachttijd. Een automatische planning kan daarna verder. Kijk bij twijfel naar de attributen `ev_reason` en `ev_limit_w` van `sensor.vp_bediening`. De waarde is een extra bovengrens en geen vermogensopdracht.

## Tarief en zonnepanelen

Kies de prijsbron van je eigen contract. Voor Tibber opent de installatiecheck de Tibber-koppeling. Voor het Nederlandse tariefblad kun je Nord Pool toevoegen en de kosten uit je eigen contract invullen. Zonneplan One kun je via de Marktplaats toevoegen. Een bestaande sensor met je volledige tariefreeks kun je direct selecteren. Gebruik je Solcast, volg dan de stappen voor je [account, dak en API-sleutel](start.md). Heb je Forecast.Solar gekozen, stel dan je eigen panelen in. Bij een eigen prognose of **Geen zonnepanelen** kun je die stap overslaan.

## EMHASS

Voor het maken van een kwartierplan is een werkende EMHASS-server nodig. Als je er al een gebruikt, vul dan het serveradres en je eigen tokens in bij **EMHASS en prognoses**. De VitaPower-installatiehulp gebruikt een geslaagde berekening om de verbinding te bevestigen. Ontbrekende tokens geven alleen aan dat de koppeling nog moet worden afgemaakt.

- **Home Assistant OS**. Kies in de VitaPower-installatiehulp voor de optionele installatie van EMHASS. Bevestig het toevoegen van de officiële EMHASS-appbron en de installatie van de app. Open de app om je instellingen te controleren en haar te starten. Gebruik je al EMHASS op een andere computer, koppel dan die server.
- **Via het Apps-menu**. [Voeg de EMHASS-app-repository toe](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fdavidusb-geek%2Femhass-add-on) en [open de EMHASS-app](https://my.home-assistant.io/redirect/supervisor_addon/?addon=5b918bf2_emhass). Kies **Installeren**, daarna **Starten** en volg de [stappen voor de kwartierplanner](planner.md).
- **Home Assistant Container**. Verbind een bestaande EMHASS-server of richt EMHASS als aparte dienst in met de [installatiehandleiding van EMHASS](https://emhass.readthedocs.io/en/stable/installation_methods.html).

Je bevestigt de installatie van een app of een externe koppeling in het eigen Home Assistant-scherm. Bij een leveranciersaccount voltooi je daar ook de aanmelding.

# VitaPower NL installeren en herstellen

VitaPower NL is de standaarddriver voor de AlphaESS VitaPower 3600 AC. De driver bouwt voort op **onsmam 0.4.0** en gebruikt de gedeelde Modbus-verbinding van Home Assistant.

## Alleen uitlezen

Kies bij een nieuwe installatie [Alleen uitlezen zonder EMHASS](installatie.md#alleen-uitlezen-zonder-emhass). Vul het lokale IP-adres van de accu in en bevestig dat de Modbus-verbinding vrij is. De wizard gebruikt poort 502 en unit 85. Na de configuratiecontrole en een herstart probeert Home Assistant de accu automatisch te koppelen. De driver leest de metingen uit en stuurt ook bij starten en stoppen geen opdrachten naar de accu.

Heb je al een lokale koppeling? Kies **Meekijken met een statusdashboard** om de beschikbare metingen te tonen. Je bestaande koppeling behoudt haar instellingen.

Voor alleen uitlezen ben je hiermee klaar. De volgende stappen gelden als je Home Assistant ook de accu wilt laten aansturen. Daarvoor moet je een accu die alleen wordt uitgelezen opnieuw koppelen met sturing.

## Voordat je sturing instelt

Sluit de VitaPower aan via haar **LAN-poort**, zoek haar lokale IP-adres op en kies in Energy Life **Eigen gebruik**. Laat voor automatische sturing de [energiezuinige modus](installatie.md#laat-de-energiezuinige-modus-uit) op **Uit** staan. Rond wijzigingen aan een bestaande bediening eerst af. Zet de externe regeling uit en controleer dat de batterij de vrijgave bevestigt. Bij de onsmam-driver zie je **Sturing** op `auto`, **Dispatch op afstand** op `off` en het ingestelde vermogen op 0 W. De fabrieksregeling kan dan zelf op het huisverbruik reageren. De VitaPower ondersteunt één Modbus TCP-client tegelijk. Geef een eerder gebruikte Modbus-verbinding vrij voordat deze driver verbinding maakt.

De driver gebruikt één verbinding voor het uitlezen en aansturen. Hij vraagt het AC-vermogen ongeveer elke 0,9 seconde op en de overige meetgroepen ongeveer elke 4,5 seconden. De werkelijke tijd hangt af van de reacties van de accu. Het tijdstip van ontvangst is geen garantie voor de leeftijd van de fysieke meting.

Bij het starten controleert de driver de identiteit van de accu. Hij wacht op twee neutrale terugmeldingen voordat hij sturing toestaat. Een onbekende actieve opdracht laat hij ongemoeid. Onderzoek bij blijvende externe sturing eerst welke andere regelaar nog actief is.

## De driver vanuit Home Assistant toevoegen

1. Geef de accu eerst vrij zoals hierboven beschreven. Open de **VitaPower installatiehulp** via **Instellingen → Apparaten & diensten → ⋮ → Opnieuw configureren**. Gebruik de begeleide route en kies **VitaPower NL installeren of bijwerken**.
2. Lees de uitleg en controleer het overzicht. Bevestig het plaatsen van de driver afzonderlijk. Wacht bij een conflict met een andere of lokaal gewijzigde driver. Bewaar dan je bestaande installatie en vergelijk de gemelde bestanden.
3. Controleer de configuratie onder **Hulpmiddelen → YAML**. Herstart **Home Assistant Core** als deze slaagt. Ga naar **Instellingen → Apparaten & diensten → Integratie toevoegen → VitaPower lokaal · EMHASS NL**. Vul het LAN-adres van je eigen accu in. De gebruikelijke poort is 502 en het Modbus-unitnummer is 85. Bij een al geconfigureerde accu open je het bestaande apparaat.
4. Zoek **Vermogen setpoint** op bij dit apparaat in **Hulpmiddelen → Statussen**. Het attribuut **opstartbeveiliging** moet **1** zijn. Controleer de meetkoppelingen en volg daarna de instructies voor [de eerste fysieke proef](hardware.md).

Controleer ook het attribuut `driver` op **VitaPower NL 0.6.19**. De driver toetst je bevestigde installatieprofiel, de gekoppelde meters, de accufase en de ingestelde grenzen. Een lagere limiet in Home Assistant blijft gelden. Je hoeft de laadgrens uit Energy Life niet over te nemen. De accu hield in de [praktijkproef](hardware.md#laadgrens-in-energy-life) de appgrens aan bij een hogere opdracht. De driver leest die instelling niet rechtstreeks uit. Voor de planning kun je de waarde apart doorgeven via [Energy Life op het dashboard](dashboard.md#energy-life).

## Herstel en geavanceerd beheer vanuit de bronbestanden

Het meegeleverde hulpprogramma draait op een computer met Python 3.10 of hoger die de HA-configuratiemap kan openen. Het werkt lokaal, ook via een gemounte netwerkshare. Het controleert de volledige inhoud van de drivermap en herkent de oorspronkelijke versies 0.3.0 en 0.4.0, de bekende referentievarianten met beveiliging 1 en de meegeleverde uitgave. Bij een onbekende versie of een eigen wijziging vermeldt het programma de map die je moet vergelijken. Houd Home Assistant op Eigen gebruik zoals hierboven beschreven en laat andere installaties of updates eerst afronden.

Gebruik in de uitgepakte installatie-zip de onderstaande opdrachten. Werk je vanuit de GitHub-broncode, vervang dan de map `driver/nl` door `driver_nl`. In dit voorbeeld staat de configuratie in `/config`.

```sh
python3 driver/nl/beheer.py check /config
python3 driver/nl/beheer.py install /config
```

Op Windows, als `H:\` de gedeelde map is waarin je `configuration.yaml` ziet:

```powershell
py -3 .\driver\nl\beheer.py check H:\
py -3 .\driver\nl\beheer.py install H:\
```

Noteer het **herstelnummer** uit de uitvoer. De eerdere drivermap en het installatieverslag staan onder `.vitapower-driver` in de HA-configuratiemap. Een herhaalde installatie van dezelfde inhoud doet niets. Na een onderbreking kun je dezelfde opdracht nogmaals uitvoeren. Het programma rondt eerst de eerdere plaatsing af. Herstart Core na de plaatsing en controleer het hierboven genoemde attribuut.

Wil je de vorige versie terugzetten? Geef de fysieke bediening eerst vrij, laat deze uit en voer uit:

```sh
python3 driver/nl/beheer.py restore /config HERSTELNUMMER
```

Vervang `HERSTELNUMMER` door het nummer van je eigen installatie. Bij een eerste installatie herstelt het programma de eerdere toestand zonder drivermap. Bij een update zet het de eerdere bestanden terug. Herstart vervolgens Core. Een oorspronkelijke 0.3.0- of 0.4.0-driver heeft geen opstartbeveiliging en kan zijn laatst opgeslagen opdracht bij opstarten opnieuw versturen.

## Opstarten, korte opdrachten en toekomstige updates

De driver herhaalt geen oude opdracht. Vóór elke schrijfactie controleert hij de actuele aanvraag en de voorwaarden voor aansturing. Hij leest de opdracht terug. Zolang de regeling actief is, moet zij het gewenste vermogen regelmatig opnieuw aanvragen. De opdracht op de accu loopt na maximaal 21 seconden af. De bewaking kan een eigen opdracht intrekken en kan niet zelfstandig meer vermogen vragen.

VitaPower NL en de oorspronkelijke integratie gebruiken hetzelfde Home Assistant-domein. Laat het automatisch bijwerken van de losse oorspronkelijke integratie uit als je VitaPower NL gebruikt. Gebruik [VitaPower volledige installatie](bijwerken.md) voor de combinatie van installatiehulp, pakketten en driver. Het oude versienummer `0.4.0` hoort bij de oorspronkelijke bron. Bij de nieuwe driver herken je de actieve variant aan het attribuut `driver` op **Vermogen setpoint**.

Wil je terug naar de vorige driver? Geef de bediening vrij, laat deze uit en kies **Herstel van de vorige driver bekijken** in de installatiehulp. Controleer het herstelnummer en de genoemde versie voordat je bevestigt. Controleer de configuratie en herstart daarna Core.

## HA accepteert een opdracht, maar de accu lijkt niets te doen

De schrijfbare **Vermogen setpoint** en de selectiestand **Sturing** tonen wat HA heeft aangenomen. De fysieke entiteiten **Dispatch op afstand**, **Dispatch vermogen** en **AC-vermogen** vertellen wat de accu terugmeldt. Geef bij een melding de tijdstippen, gebruikte acties en deze terugmeldingen door. De volgorde telt: een expliciete setpointactie geeft een korte toestemming; `on` zonder een verse setpointactie start geen opdracht. Die toestemming blijft begrensd door haar oorspronkelijke looptijd, ook bij een kwartierwissel. Een 0 W-opdracht kan worden herkend aan actieve fysieke dispatch met vermogen 0 W, terwijl het AC-vermogen nog enig eigenverbruik kan tonen.

Controleer in Energy Life onder **Batterij → Meer details → Host → Instellingen → Batterij-uitbreiding** of de schakelaar aan staat en welke voortgangsmelding er is. De menuoptie zelf bewijst geen lopende uitbreiding. Volgens AlphaESS schakelt de functie na een geslaagde uitbreiding automatisch uit. Een actieve voorbereiding kan zelf laden of ontladen; de beschikbare documentatie bewijst niet dat die functie iedere Modbus-opdracht blokkeert. Start geen nieuwe uitbreiding om een driverprobleem te testen. [Officiële uitleg van Battery Expansion](https://docs.alphaess.com/apps/energy-life/use-energy-life/device-control/battery-expansion.html)

Vermeld ook de Energy Life-modus, de omvormerfirmware, de SOC en eventuele accufouten. Gebruik één Modbus TCP-client. Op een driefasenaansluiting blijven de fasemetingen en fasegrenzen nodig; de som van de drie P1-fasen vervangt de meting van de accufase niet. Eén VitaPower op een bevestigde L1, L2 of L3 kan actief worden geregeld met de oorspronkelijke fasekanalen van één HomeWizard P1 en het passende aansluitprofiel. Bij een onbekende fase, ontbrekende fasekanalen of meerdere hoofdunits blijft het bij meekijken en proefplanning.

De twee dagtellers beginnen bij de eerste meting en beginnen op lokale middernacht opnieuw. **Energie geladen van net vandaag** is de opname aan de AC-zijde van de batterij, inclusief eigen zonnestroom en omzettingsverlies. **Energie ontladen vandaag** volgt de ontlaadteller van de accu. De cumulatieve waarden van de accu kunnen enkele minuten achterlopen.

De meegeleverde driver en Modbus-bibliotheek vallen onder Apache-2.0. De oorspronkelijke copyrightvermeldingen en de beschrijving van de lokale wijzigingen staan in de drivermap. [Officiële bronversie 0.4.0](https://github.com/onsmam/HA-Alphaess-vitapower/tree/d5b985f36380d5c987135a730438b934509ab3d1)

## Diagnose van een korte onderbreking

Viel het laden stil rond een planwissel? Bekijk in **Hulpmiddelen → Statussen** bij `sensor.vp_regelstatus` het attribuut `last_plan_request`. Daar staan de aanleiding (`reason`), het tijdstip (`requested_at`) en indien beschikbaar de entiteit (`source`) van de laatste aanvraag door de plannerautomatisering. Controleer aan de hand van `plan_revision` en `activation_reason` of er ook een nieuw plan actief werd.

Bij `gewijzigde_vraag` laat `deviation_at_request` zien of de huisvraag, de acculading of beide bij de aanvraag afweken. De verschillen staan in `house_delta_w` (watt) en `soc_delta_pct` (procentpunt). Het gaat om een momentopname. Een eerdere afwijking kan alweer verdwenen zijn. Uit de totale huisvraag kun je ook niet afleiden welk apparaat aansloeg.

Open de integratie **AlphaESS VitaPower (Modbus)** onder **Instellingen → Apparaten & diensten** en download de diagnose. Bij een beheerde driver met sturing bevat `recent_dispatch_events` de laatste 32 gebeurtenissen sinds het laden van de driver. Naast fouten en bevestigde nulovergangen zie je vanaf 0.6.18 een geslaagde overgang tijdens automatisch laden als `charge_handover`. Vergelijk `requested_w` met `confirmed_w` en met het gemeten AC-vermogen. Een bevestiging vertelt alleen welke opdracht de omvormer heeft geaccepteerd.

Bij een time-out geldt één gezamenlijke deadline van drie seconden. In `dispatch_trace` staan bij `recent` en `anomalies` de tijden in milliseconden voor wachten op de bus (`bus_wait_ms`), vooraf uitlezen (`pre_read_ms`), controles (`checks_ms`), schrijven (`write_ms`) en teruglezen (`readback_ms`). De wachttijd voor de bus staat los van `elapsed_ms`, dat pas begint na het verkrijgen van de bus. Een overgeslagen stap heeft geen tijd. Bij een onderbreking zie je de tijd tot de fout. Als de bus nooit beschikbaar kwam, kan alleen de foutstap bekend zijn. Het bereiken van de deadline tijdens het teruglezen bewijst op zichzelf geen trage reactie van de omvormer.

Bij een geweigerde laadopdracht geeft `substage` de stap aan. De eerste controle heet `first_permit`. De tweede controle vlak vóór het schrijven heet `second_permit`. De beschikbare ruimte kan tussen beide controles veranderen. Vanaf 0.6.12 vermeldt de driver waar mogelijk ook welke grens de opdracht tegenhield.

| Veld | Betekenis |
|---|---|
| `charge_limiter` | De bepalende grens, bijvoorbeeld `grid` voor de netruimte, `branch` voor de groep of `bms` voor de accubeveiliging. |
| `charge_limit_w` | Het op dat moment toegestane laadvermogen volgens die grens, naar beneden afgerond op hele watts. Bij geen ruimte staat hier 0 W. |
| `charge_limits_w` | De afzonderlijke grenzen die de driver bij deze controle heeft vergeleken. |

Vergelijk het gevraagde vermogen met de grens in dezelfde melding. Een eerdere schatting op het dashboard kan nog op andere metingen berusten. Ontbreken de grensvelden, dan kun je de oorzaak niet uit het gevraagde vermogen alleen afleiden.

In `ac_poll` staan het langste ontvangstinterval, het aantal intervallen boven drie seconden en het laatste tijdstip van zo’n onderbreking. `interleaved_polls` telt hoe vaak een al verschuldigde AC-meting tussen langzame uitlezingen is uitgevoerd. Dit zijn ontvangsttijden in Home Assistant. De fysieke meettijd in de accu blijft onbekend.

Bij een trage controle kan de resterende looptijd van een opdracht korter worden. `shortened_dispatches` telt zulke bevestigde opdrachten. De driver verlengt de toestemming niet, schrijft een onbevestigde opdracht niet blind opnieuw en controleert de teruggelezen registers.


## Extra registers

Zet **Extra registers uitlezen** aan als je aanvullende meetgegevens nodig hebt. Deze optie staat standaard uit. De driver hergebruikt ontvangen gegevens en leest waar mogelijk één aanvullend blok per keer. Voor zo'n aanvraag is 300 ms beschikbaar. Na een fout wacht de driver minimaal vijf minuten voor hetzelfde blok. Voor langzaam opgevraagde identificatievelden geldt zes uur. De overige blokken kunnen wel gegevens blijven geven. Schakel extra uitlezing weer uit als je verbindingsproblemen merkt.

In de diagnose bevat `extra_registers` het aantal pogingen (`reads`) en een gezamenlijke teller (`errors`). Vanaf 0.6.19 zie je drie afzonderlijke aantallen.

- `read_errors` telt time-outs, transportproblemen en ongeldige antwoorden.
- `unusable_values` telt ontvangen waarden die de driver niet kan gebruiken, bijvoorbeeld een leeg optioneel veld.
- `internal_errors` telt problemen bij de verwerking.

Bekijk `blocks` voor de telling per registerblok en `events` voor de laatste zestien fout- en herstelmeldingen met tijd in UTC. `events_dropped` vertelt hoeveel oudere meldingen uit het overzicht verdwenen zijn. Een blok kan meerdere sensoren leveren. Een fout op 0x044B kan daardoor twee foutmaskers tegelijk onbeschikbaar maken. Bewaar de diagnose vóór een herstart. Controleer afzonderlijk de sturing, de P1-meting en het gemeten AC-vermogen.

Bij een planwissel is `planned_w` het geplande accuvermogen en `forecast_net_w` de voorspelde netto huisvraag. De eerste waarde kan veranderen terwijl de tweede gelijk blijft.

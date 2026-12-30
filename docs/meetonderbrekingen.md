# P1 en accuvermogen naast elkaar

In de Home Assistant-diagnose van de integratie staan bij actieve bediening de meest recente meetonderbrekingen onder `signal_watch`. De waarnemer gebruikt de bestaande metingen, zonder extra netwerkverkeer of wijzigingen aan de regeling.

## De tijden lezen

Pas nadat beide bronnen geldig zijn, start de waarneming. De controle loopt mee met de bediening, gewoonlijk eens per seconde. Tijden met achtervoegsel `_ts` zijn Unix-seconden. Het gaat om de eerste waarneming van een afwijking, niet om de exacte uitvaltijd van een apparaat. De onafhankelijke veiligheidsgrenzen in de regeling blijven gelden.

| Veld | Betekenis |
| --- | --- |
| `p1_since` | De P1-status was ongeldig of de netmeting ontbrak of was ouder dan vijf seconden. |
| `grid_missing` | De netvermogensmeting zelf ontbrak, was te oud of had een onbruikbare tijd. Bij een geldige vermogensmeting kunnen spanning, stroom en samenhang nog afwijken. |
| `ac_since` | De AC-vermogensmeting ontbrak of was ouder dan vijf seconden. Een geldige nulwaarde telt mee. |
| `overlap` | Beide bronnen waren tijdens minstens één controle tegelijk ongeldig. Controleer de lokale verbinding, de logboeken en een eventuele routerherstart voordat je een oorzaak aanwijst. |
| `end_reason` | Bij `both_valid` waren beide bronnen weer bruikbaar. Bij `observer_gap` eindigt de meting op de laatste bekende controle door een klokwijziging of meer dan drie seconden zonder controle. |

`elapsed_s` is de duur van de hele waargenomen periode totdat beide metingen weer geldig waren of de waarneming werd onderbroken. De twee bronnen kunnen binnen die periode ieder op andere momenten zijn hersteld.

Een lopende afwijking staat in `active`. De laatste 24 afgesloten perioden staan in `events`. De diagnose vermeldt hoeveel oudere perioden zijn vervallen. Bij herladen begint de meting opnieuw. De tijden geven geen uitsluitsel over de fysieke slaapstand.

## Late leesantwoorden

In `extra_registers.timeouts` staan de laatste 64 time-outs van de optionele diagnostiek met UTC-tijd, register, aantal woorden en verstreken tijd in milliseconden. De gewone metingen en vermogensopdrachten krijgen voorrang. Een optionele meting krijgt 300 ms. Na een time-out wacht dat blok minimaal vijf minuten voor een volgende poging, ook bij een korte meetonderbreking. Die wachttijd blijft bewaard zolang de integratie geladen is.

In `modbus_calls` telt `total` de reguliere metingen, optionele metingen (`optional_reads`) en de lees- en schrijfverzoeken voor de aansturing bij elkaar op. Een mislukt verzoek telt mee. Dit is geen telling van TCP-pakketten.

Een late FC03-reactie is een leesantwoord. Vergelijk het tijdstip en het aantal woorden met de logmelding van de Modbus-bibliotheek. Bij FC03 is het aantal databytes tweemaal het aantal woorden. Dezelfde lengte en een passend tijdstip zijn aanwijzingen. Het antwoord zelf noemt het startregister niet. Trek hieruit geen conclusie dat een schrijfopdracht is mislukt. Deel geen ruwe telegrammen of complete systeemlogs openbaar.

Controleer bij een werkelijke onderbreking ook de opdrachtbevestiging, het fysieke AC-vermogen en eventuele fouten bij vrijgave. [Waarnemen bij rust](energiezuinige-modus.md)

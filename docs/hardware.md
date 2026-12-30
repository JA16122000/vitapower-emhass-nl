# Fysieke VitaPower-regeling instellen

Begin in meeleesstand. De planner en het dashboard werken onafhankelijk van de fysieke hoofdschakelaar. Bevestig je installatieprofiel voor iedere eerste fysieke proef. De profielen dekken één VitaPower 3600 AC op één bemeten accufase, met nul tot drie VitaMate-uitbreidingen, volgens de voorwaarden bij de gekozen aansluiting. De lokale driver hoort bij de VitaPower-integratie. Zie [Compatibiliteit en herkomst](compatibiliteit.md).

## Meetbronnen koppelen

Kies de meters in de wizard via **Mijn opstelling, meters en planner instellen**. Neem de getoonde wijzigingen zelf over in `vitapower/meters.yaml` uit het aanvullende pakket en laat de installatiehulp ze opnieuw controleren. Open **Ontwikkelaarstools → Statussen** om de richting, waarde en eenheid te controleren. De P1-hoofdmeter moet zowel de woning als de accu meten. Gebruik voor vermogen, stroom en spanning waarden uit hetzelfde telegram. Een update per seconde is geschikt voor snelle bijregeling.

| Genormaliseerde entiteit | Betekenis | Voorbeeld bij stabiel laden |
|---|---|---|
| `sensor.vp_grid_power` | P1-actief vermogen in W, import positief | De netafname neemt toe |
| `sensor.vp_voltage`, `sensor.vp_grid_current` | Spanning in V en effectieve stroom in A van dezelfde netfase | De stroom stijgt bij gelijkblijvend huisverbruik |
| `sensor.vp_battery_power` | Werkelijk AC-vermogen in W, ontladen positief | Ongeveer −300 W bij een opdracht van +300 W |
| `sensor.vp_soc` | Laadpercentage van de batterij | 0 tot 100% |
| `sensor.vp_confirmed_setpoint` | Fysiek teruggelezen doelvermogen in W, laden positief | +300 W. Bij de ingebouwde driver is de tekenfactor van **Dispatch-vermogen** −1 |

Controleer in Statussen dat het attribuut `source_reported_ts` doorloopt voor alle zes, ook als de meetwaarde gelijk blijft. Bij VitaPower NL mogen de P1-waarden en de bijbehorende rapporten in Home Assistant maximaal 5 seconden oud zijn. De drie rapportagetijden mogen hoogstens 0,6 seconde uiteenliggen. De woningmeting gebruikt 207–253 V en een consistent verband tussen W, V en A. De snelle directe omkering gebruikt P1-gegevens van maximaal 3 seconden oud.

## Bedieningsentiteiten koppelen

Open in de wizard de stap voor lokale accubediening. Controleer de getoonde sleutels en neem de wijzigingen zelf over in `vitapower/hardware.yaml`. Zoek onder **Instellingen → Apparaten & diensten → VitaPower installatiehulp → Entiteiten** de functies uit de tabel. Controleer op het apparaat ook de standaard uitgeschakelde entiteiten en activeer benodigde sensoren. Kopieer de daadwerkelijke entity-ID per functie.

| Sleutel(s) in hardware.yaml | Functie op de VitaPower |
|---|---|
| `writer_number` | Schrijfbaar **Vermogen setpoint**, W, positief laden. Minimaal een negatief en een positief instelbaar doel en stapgrootte 1 of 10 W. |
| `writer_select`, `remote_option`, `release_option` | **Sturing**. De native opties bij deze driver zijn respectievelijk `on` en `auto`. `off` is bij deze driver een actieve 0 W-opdracht. |
| `remote_active` | **Dispatch op afstand**, de fysieke terugmelding van het apparaat. |
| `inverter_voltage` | Actuele **netspanning aan de AC-klemmen van de omvormer** in V. Kies de netspanning van dezelfde gemeten accu. |
| `charge_limit`, `discharge_limit` | Gemeten **Maximaal laadvermogen** en **Maximaal ontlaadvermogen** van het BMS, beide in W met positieve plafonds. |
| `soc_min`, `soc_max` | **Ontlaadgrens SOC** en **Laadgrens SOC** van de accu, in %. |
| `battery_fault`, `battery_warning`, `inverter_fault`, `system_fault` | Afzonderlijke signalen voor batterijfout, batterijwaarschuwing, omvormerfout en systeemfout. Alle vier moeten recent `off` melden. |
| `charge_ac_limit`, `discharge_ac_limit` | Eventuele extra AC-plafonds uit je eigen installatie, W, positief. Bij `null` berekent de regelaar zijn AC-ruimte uit de P1-meting en je ingestelde grenzen. Bij een ingevulde maar onbeschikbare bron vervalt het advies. |

Controleer de configuratie en herstart Home Assistant volgens de [installatiehandleiding](installatie.md). De hoofdschakelaar start uit en de vier lokale vermogens- en stroomlimieten beginnen op 0. Stel de volgende helpers via hun detailvenster in. Bij een volgende start blijven de vier ingestelde limieten bewaard.

| Helper | Waarde die je invult |
|---|---|
| `input_number.vp_main_limit_a` | Toegestane amperes op de hoofdaansluiting volgens de gegevens van je eigen aansluiting. De software houdt 0,5 A marge op de laagste van de bevestigde hoofdzekering per fase en de lokale instelling. Bij een eerder profiel geldt maximaal 24,5 A totdat je de aansluiting opnieuw bevestigt. |
| `input_number.vp_branch_limit_a` | Toegestane stroom voor de accu op deze groep, maximaal 16 A. Houd bij een gedeelde stekkergroep rekening met gelijktijdig verbruik van andere apparaten. Kies voor de eerste proef een lagere waarde. |
| `input_number.vp_charge_limit_w` | Gewenst lokaal maximum bij laden. Het aansluitprofiel begrenst het resultaat verder. Kies voor de eerste proef bijvoorbeeld 300 W als de groep en accu die ruimte hebben. |
| `input_number.vp_discharge_limit_w` | Gewenst lokaal maximum bij ontladen. Vul beide vermogensgrenzen in en controleer ze tegen het bevestigde profiel. |

De regelaar telt het gemeten AC-vermogen bij het P1-netvermogen op om de huisvraag zonder accu te schatten. Hij reserveert ook ruimte voor de niet-actieve stroomcomponent. Het laagste toepasselijke plafond van meetwaarden, BMS, lokale instellingen en schrijfbare entiteit begrenst het doel. Een meet- en regelvertraging kan kortdurend overschrijding of teruglevering geven. De installatiebeveiliging en de opgegeven belastbaarheid van de groep blijven bepalend.

### Wanneer kun je 3.680 W kiezen?

Voor de uitvoeringen van 8, 12 en 16 kWh noemt AlphaESS maximaal **3.680 W en 16 A** bij een geschikte vaste aansluiting, eigen groep en vermogensvrijgave. Voor 4 kWh is dat maximaal **2.000 W**. Bij het stekkerprofiel geldt in de software maximaal **800 W** in beide richtingen. Neem de passende lagere grenzen uit de gegevens van jouw installatie over. Met alleen een P1-meting weet de regelaar niet hoeveel andere apparaten op dezelfde eindgroep gebruiken. Ook de belastbaarheid van een contactdoos of kabel kan de P1-meter niet vaststellen. [Aansluitprofielen](compatibiliteit.md) [Nederlandse voorwaarden en vermogensvrijgave van AlphaESS](https://www.alphaess.nl/products/alphaess-vitapower-3600-ac) · [Aansluitvoorwaarden van de fabrikant](https://docs.alphaess.com/nl/products/plug-in/alpha-3600-ac/manual-for-users/installation)

Ook bij een plan van 3.680 W kan de werkelijke opdracht lager zijn. Bij 222 V op de omvormer en een groepslimiet van 16 A is er ruimte voor 3.552 W. De regeling rondt de aanvraag omlaag naar 3.550 W en kan verder terugregelen als de hoofdmeting of de accu daarom vraagt. Dit geldt bij automatisch én handmatig laden.

### Laadgrens in Energy Life

**De accu respecteerde de ingestelde appgrens ook bij een hogere opdracht van Home Assistant.** We hebben dit op 24 december 2026 getest met VitaPower NL 0.6.1 op één vast aangesloten VitaPower 3600 AC van 8 kWh. De proef duurde 28 seconden.

| Wat vergeleken we? | Resultaat |
|---|---|
| Maximale laadinstelling in Energy Life | 3.200 W |
| Laadgrens in Home Assistant | 3.680 W |
| Eerste opdracht van Home Assistant | 3.680 W |
| Door de accu bevestigde opdracht | Eerst 3.680 W, daarna 3.660 W |
| Gemeten AC-laadvermogen na de opbouw | 3.198 tot 3.202 W |
| Tijdgewogen gemiddelde over de laatste 15,3 seconden van de laadproef | 3.199,86 W |

De omvormer meldde tegen het einde 229 V. Met de ingestelde groepsgrens van 16 A rondde de regeling de opdracht toen omlaag naar 3.660 W. Het gemeten vermogen bleef rond 3.200 W. Na de proef keerde de regeling terug naar **Automatisch**.

**Zo lees je de metingen.** De teruggelezen opdracht laat zien welk doel de accu heeft geaccepteerd. Het AC-vermogen van de omvormer laat zien hoeveel vermogen de accu werkelijk opneemt. De tabel toont laden als een positief getal. In de ruwe AC-sensor heeft laden een minteken.

**Gevolg voor de planning.** Je hoeft de laadgrens uit de app niet dubbel in te vullen. VitaPower NL leest de appinstelling zelf niet uit. De sensoren voor het maximale laadvermogen van het batterijbeheersysteem (BMS) en de lokaal toegepaste AC-laadgrens geven andere waarden weer. Daardoor kan de planner meer energie in een kwartier verwachten dan de accu opneemt. Bij constant 3.680 W is dat 0,92 kWh per kwartier, bij 3.200 W is het 0,80 kWh.

Wil je de planning hierop afstemmen, vul dan op het dashboard onder [Energy Life](dashboard.md#energy-life) het veld **Laden** in. De fysieke laadgrens in Home Assistant kan blijven staan. Houd de installatiegrenzen altijd aan. Deze proef ging over laden op deze opstelling. Ontladen is afzonderlijk te beoordelen.

## De eerste proef

Controleer in Energy Life bij **Master → Instellingen** dat **Energiezuinige modus** op **Uit** staat. AlphaESS waarschuwt dat wekken op afstand niet mogelijk is. Automatisch ontwaken via lokale Modbus is nog niet bevestigd. [Uitleg en stappen](installatie.md#laat-de-energiezuinige-modus-uit)

1. Controleer dat de native **Sturing** op `auto` staat en **Dispatch op afstand** uit is. Geef een eerdere externe regelaar eerst via die regelaar vrij. De pakketbediening begint uitsluitend vanuit deze uitgangspositie. Bij native `off` houdt de driver actief 0 W vast.
2. Laat **VP fysieke regeling inschakelen** uit. Bekijk het actuele plan en de advieswaarde in `sensor.vp_control_advice`. Het fysieke setpoint hoort niet te veranderen. Een tijdelijke opdracht kan pas starten als de fysieke bediening is ingeschakeld en de installatie gereed is.
3. Kies **Stand-by**, schakel **VP fysieke regeling inschakelen** bewust in en controleer native stand `on`, fysieke dispatch actief en bevestigd vermogen 0 W. Start vervolgens een korte opdracht via **Laden** met een kleine vermogensgrens en vergelijk gewenst, bevestigd en gemeten vermogen. Laat de waarden stabiliseren. Bij **Ontladen** moet de netafname bij voldoende huisvraag richting nul lopen.
4. Zet de hoofdschakelaar uit. Controleer dat de native stand terugkeert naar `auto`, de fysieke dispatch uitgaat en de schrijfbare aanvraag wordt gewist. Bij een handmatige stand springt **Accubediening** naar **Automatisch**. Je kunt daarna opnieuw beslissen of het pakket het actuele automatisch kwartierplan mag volgen.

Bij **Automatisch** laadt het pakket in een laag kwartier volgens het plan of uit beschikbaar zonneoverschot. Een middenkwartier gebruikt uitsluitend gemeten zonneoverschot, met 25 W marge. In een hoog kwartier volgt de ontlading de gemeten huisvraag richting nul, ook als de kwartierprognose lager uitviel. De effectieve ondergrens is de hoogste van 10%, de apparaatgrens, het ingestelde modelminimum en de gekozen reserve. Een koerswijziging van de prijsbron, een verlopen plan of een ontbrekend actueel kwartier onderbreekt de automatische regeling totdat een nieuw geldig plan beschikbaar is.

**Ontladen** en de hoge prijsband volgen P1 elke seconde. De andere standen herberekenen om de 5 seconden. Bij een omschakeling van laden naar ontladen mag de regeling direct de gemeten huisvraag volgen wanneer aanvraag, bevestiging en werkelijk AC-vermogen al voldoende lang stabiel overeenkomen. Bij onduidelijke terugmelding of een onvoltooide omkering houdt de regelaar in of gaat eerst via 0. **Stand-by** houdt actief 0 W zolang de fysieke regeling is ingeschakeld.

## Wat je ziet bij een onderbreking

Een ontbrekend meetpunt, een foutmelding, een niet-bruikbare prijsplanning in Automatisch of een ongeldige grens maakt het uitvoeradvies onbeschikbaar. Bij een eigen lopende opdracht kiest de regeling de native stand `auto`. Na fysieke vrijgave zet ze de lokale vermogensaanvraag op 0. De fabrikant bepaalt het gedrag in `auto` en de accu kan dan zelfstandig laden of ontladen.

De afzonderlijke HA-watchdog controleert om de 10 seconden of de regelautomatisering draait. Bij stilvallen gedurende meer dan 25 seconden of langer dan 30 seconden ontbrekende opdrachtbevestiging pauzeert hij vanaf **0.5.0b29** de uitvoering en geeft de fysieke opdracht vrij. Je keuze op de hoofdschakelaar blijft bewaard. De installatiestatus en een lokale melding tonen de pauze. Een gewijzigde gevraagde waarde kan even op bevestiging wachten. De beveiligde driver accepteert kortlopende opdrachten van de actieve regeling. Een opdracht van VitaPower NL heeft bij verzending een looptijd van maximaal 21 seconden. Zodra de regeling geen nieuwe geldige opdracht geeft, neemt de VitaPower de eigen bediening weer over.

Een communicatiepauze duurt minimaal één minuut. Hervatten vereist daarnaast een bevestigde fysieke nulopdracht en vrijgave, een ingeschakelde regelautomatisering en twintig seconden onafgebroken geldige regelvoorwaarden: de gewone profiel-, meet-, storings-, SOC-, limiet- en plancontroles blijven actief. Voor iedere echte schrijfactie worden de voorwaarden opnieuw gecontroleerd. Bij herhaalde onderbrekingen loopt de minimumwachttijd op tot 2, 4, 8 en maximaal 15 minuten. Na vijf minuten hervat en bevestigd bedrijf wordt die teller gewist. Een storing die blijft bestaan houdt de uitvoering gepauzeerd. Een handmatig uitgezette hoofdschakelaar wordt hierbij nooit aangezet.

Zet vóór het verwijderen of vervangen van de regeling de fysieke hoofdschakelaar uit en controleer de vrijgave op de omvormer. Bij een geplande Core-stop geeft de regeling de opdracht vrij. Vanaf **0.5.0b29** herstelt de volgende start je keuze op de hoofdschakelaar; de pakketkeuze begint op **Automatisch** en de uitvoering begint gepauzeerd. Een nieuwe installatie zonder eerdere keuze begint met de hoofdschakelaar uit. De driver moet de oude opdracht vrijgeven en de terugmelding bevestigen. Na twintig seconden geldige voorwaarden kan een eerder ingeschakelde regeling hervatten. Automatisch vereist bovendien een nieuwe geldige berekening voor deze sessie en dit kwartier. Een ontbrekende prijs, meter of EMHASS-verbinding zie je terug in de installatiestatus. [Driver installeren en herstellen](driver.md)

Stond de hoofdschakelaar al uit door een watchdog-stop van een oudere versie? Controleer na het bijwerken de vrijgave en metingen en zet hem eenmaal bewust aan. Een oude uitstand bewijst niet of je die zelf gekozen had; de update neemt die beslissing niet over.

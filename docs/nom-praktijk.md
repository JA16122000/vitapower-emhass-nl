# Nul op de meter en de reactietijd van de accu

Bij nul op de meter (NOM) regelt de accu op het gemeten overschot of verbruik. Een register kan de nieuwe opdracht al bevestigen terwijl de omvormer het vorige vermogen nog levert. Houd de opdracht, de terugmelding en de AC-meting daarom apart.

## Herhaalbare controle zonder apparatuur

Voer vanuit de projectmap met de [testafhankelijkheden](testen.md) deze opdracht uit.

```sh
python -B -m unittest discover -s tests -p test_nom_praktijk.py -v
```

De tests (`tests/test_nom_praktijk.py`) roepen de Jinja-regeling en de controle vlak voor het schrijven aan. Ze bieden de planresultaten aan als invoer. Ze starten geen planner, Home Assistant of Modbus-verbinding.

| Situatie | Wat de test controleert |
|---|---|
| Extra zonneoverschot van 10, 20, 30 of 40 W | Na een onderbreking begint de wachttijd opnieuw. Zowel P1 als AC moeten acht seconden onderbouwen. Een tussentijds plan kan NOM niet omkeren. |
| Huisontlading tijdens NOM, daarna Automatisch | Een berekening die vóór de wissel begon en erna binnenkomt, geeft geen nieuwe toestemming. De regeling kan een nulopdracht maximaal 1,5 seconde tegenhouden vanaf de wissel. Bij een vers plan telt ook de belasting vlak voor de opdracht. |
| Zonnelading tijdens NOM, daarna Automatisch | De korte overbrugging voor huisontlading geldt niet voor laden. |
| Huisverbruik daalt van 1.670 naar 120 W | De regeling vraagt op de eerste P1-meting 120 W ontlading. Het model vergelijkt de eerste AC-daling, twee opeenvolgende AC-metingen binnen 20 W van het doel en het aantal seconden met meer dan 100 W teruglevering bij twee reactiesnelheden. |
| Dezelfde ontlading gaat over in 705 W netto zonneoverschot | Laden vereist eerst een bevestigde nulopdracht, AC binnen 45 W van nul en een nieuwere P1-meting. Het uiteindelijke laaddoel is 680 W door de marge van 25 W. |

Het rekenmodel gebruikt stappen van 0,1 seconde, P1 elke seconde en AC elke 0,9 of 1,0 seconde. De bevestiging volgt na 0,35 seconde. De twee fictieve omvormers beginnen na 1,5 of 3,5 seconden te reageren en veranderen maximaal 500 of 300 W per seconde. Dit zijn gekozen testwaarden. Werkelijke bronvertraging, ruis en interne begrenzing kunnen afwijken.

## Vergelijking met bestaande praktijkgegevens

1. Noteer de geladen softwareversie en het tijdvak. Kies perioden met vrije accucapaciteit, herkenbaar zonneoverschot of een natuurlijke verbruiksdaling. Gebruik bestaande gegevens en laat de installatie ongemoeid.
2. Bewaar bij P1 de meetwaarden voor vermogen, spanning en stroom uit dezelfde meetcyclus. Noteer bij P1, AC en bevestiging de beschikbare brontijd en ontvangsttijd apart. Markeer ontbrekende of verouderde metingen. Een herhaalde waarde zonder nieuw bronbericht telt niet als extra waarneming.
3. Vergelijk bij een kleine verhoging het begin van de onafgebroken afwijking met beide meetreeksen. Noteer bij een standwisseling het precieze tijdstip, start en ontvangst van beide plannen, de kwartiergrens en de laatste bevestigde opdracht. Vermeld afzonderlijk of de accu al laadde of het huis voedde.
4. Meet vanaf het eerste samenhangende P1-bericht de tijd tot de aanvraag, de bevestiging, de eerste waarneembare AC-verandering en twee opeenvolgende AC-metingen binnen 20 W van de opdracht. Noteer ook de piek en duur van teruglevering boven 100 W. Splits het meetvenster als de opdracht wijzigt.
5. Bij een verschuiving in de tijd tussen P1 en AC kan de berekende huislast tijdelijk afwijken. Vergelijk daarom ook de twee losse meetreeksen. De eerste zichtbare AC-verandering begrenst de responstijd slechts tot de resolutie van de metingen. Rapporteer een ontbrekend scenario of een meetgat als onbeoordeeld.

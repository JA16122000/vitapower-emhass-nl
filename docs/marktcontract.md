# Nederlands dynamisch contract via Nord Pool

Heeft je energieleverancier geen passende all-in-prijssensor? Deze optionele route zet de Nederlandse day-aheadprijs om naar een variabel inkooptarief volgens je eigen contractblad. De naam in de leveranciersselector kiest jouw ingestelde contract. Het pakket bevat geen actuele belastingen of standaardopslag voor een merk.

## Controleer eerst de prijsformule

Gebruik deze route als jouw contract de Nederlandse Nord Pool-prijs in EUR/MWh volgt en het variabele inkooptarief per kWh exact zo wordt opgebouwd:

```text
(spotprijs_EUR_per_MWh / 1000 + inkoopopslag_ex_btw_per_kWh
 + energiebelasting_ex_btw_per_kWh) × (1 + btw_percentage / 100)
```

De berekening verwerkt ook negatieve beurs- en contractprijzen. De vaste abonnementskosten, vaste leveringskosten, belastingvermindering en terugleververgoedingen horen buiten deze kwartierprijs. Krijg je bijvoorbeeld een bonus per zonne-uur, geldt een minimumprijs, een opslag in procenten of een andere beursindex? Koppel dan de daadwerkelijke all-in-prijzen via je eigen contractprijssensor. [Andere prijsbronnen](prijzen.md)

## Inrichten

1. Voeg in Home Assistant bij **Instellingen → Apparaten & diensten → Integratie toevoegen** de officiële integratie **Nord Pool** toe. Kies **NL** en **EUR**. Gebruik voor deze Nederlandse markt de HA-tijdzone **Europe/Amsterdam**.
2. Ga naar **Ontwikkelaarstools → Acties** en zoek **Nord Pool: Get price indices for date**. Selecteer de integratie, kies vandaag, NL, EUR en de intervalduur volgens jouw tariefblad. Bekijk de YAML om het veld `config_entry` over te nemen. De **actie** retourneert EUR per **MWh**. De gewone Nord Pool-sensor toont EUR per kWh en is hier geen invoer. [Officiële actie met voorbeeld en antwoordformaat](https://www.home-assistant.io/actions/nordpool.get_price_indices_for_date/)
3. Plaats de aanvullende bestanden uit `Home-Assistant-installatie.zip` volgens de [installatiehandleiding](installatie.md). Kies in de installatiehulp jouw leverancier met de Nederlandse beursprijsroute. Selecteer de Nord Pool-koppeling.
4. Vul de ingangsdatum en de laatste geldige datum van je tariefblad in. Neem de getoonde wijzigingen zelf over in `/config/vitapower/marktcontract.yaml`. De einddatum telt mee. Vul de opslag en energiebelasting in **€/kWh exclusief btw**, het btw-percentage als percentage en het tariefinterval als geheel getal **15** of **60**. Gebruik 60 uitsluitend als jouw contract een prijs per heel uur afrekent. Vink de bevestiging in de wizard aan wanneer je de formule en alle waarden hebt gecontroleerd. Voor een extra leverancier kun je een nieuw blok met diens eigen voorwaarden toevoegen.
5. Voor een merk zonder ingestelde eigen prijsbron gebruikt de selector automatisch de berekende contractprijzen met de ingestelde intervalduur. Een eigen bronkoppeling bij hetzelfde merk heeft voorrang. Laat die koppeling weg wanneer je de Nord Pool-route wilt gebruiken.
6. Controleer de HA-configuratie en herlaad de gewijzigde configuratie volgens de [installatiehandleiding](installatie.md). Kies jouw leverancier op het dashboard. Bij `sensor.vp_contracttarief` moet `supplier` exact de selectie tonen, met `status: ok` en onder `prices` een volledige dag. In `sensor.vp_prices` verschijnt de lijst voor de planner. Vergelijk twee tijdvakken met de app of publicatie van je leverancier, bij voorkeur ook een negatief geprijsd tijdvak.

De adapter controleert bij elke aanvraag of de geselecteerde Nord Pool-koppeling geladen is. Bij een eigen prijsbron, een ontbrekende koppeling of een ongeldig tariefblad vraagt hij geen prijzen op. Bij een bronwissel tijdens een aanvraag vervalt het antwoord. Na herstel controleert de adapter de koppeling opnieuw bij de volgende halfuurcontrole of leverancierswissel. [Bestaande pakketten bijwerken](prijzen.md#bestaande-pakketten-bijwerken)

## Wat gebeurt er morgen?

Elk half uur en bij wijziging van de leverancier vraagt de adapter de prijzen van vandaag op. Vanaf 12 uur probeert hij ook morgen op te halen. De beurs publiceert deze doorgaans rond 13 uur lokale tijd. Ieder tijdvak moet de juiste duur en tijdzone hebben en samen moeten ze precies de Nederlandse kalenderdag bestrijken, ook bij 23- en 25-uursdagen. Een onvolledige, nog ongepubliceerde of buiten de geldigheid van het tariefblad vallende dag krijgt geen prijzen. `status_morgen` geeft aan wat er met die dag is gebeurd. Werk het tariefblad bij wanneer een bedrag of btw-percentage verandert. [Nord Pool in Home Assistant](https://www.home-assistant.io/integrations/nordpool/)

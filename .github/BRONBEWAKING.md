# Bronbewaking voor VitaPower NL

## Planning

De broncontrole op `main` heeft twee startmogelijkheden. GitHub kan een geplande start aanleveren. Daarnaast vraagt de lopende workflow na vijf minuten een vervolg aan, tenzij er al een nieuwere actieve uitvoering voor de huidige `main` klaarstaat. Een wachtrijvermelding ouder dan vijf minuten, van een oudere commit of zonder betrouwbare tijd telt niet mee. Een uitgeschakelde workflow stopt de keten. Controleer de werkelijke starttijden en het resultaat van de stap **voorbereiden**. Een geslaagde aanvraag voor een vervolg bewijst op zichzelf geen uitvoering.

## Nieuwe versie van onsmam

Vergelijk wijzigingen van onsmam vanaf VitaPower 0.6.24 met de [ingebouwde NL-driver](../custom_components/vitapower_setup/driver) in `custom_components/vitapower_setup/driver` op de actuele `main`. De mappen `driver_nl/` en `driver/` blijven beschikbaar voor historische vergelijking, compatibiliteit en herstel.

Een nieuwere stabiele onsmam-versie verschijnt met de commitvergelijking in de samenvatting van de broncontrole. Het automatische onderhoud laat de ingebouwde driver, beide historische mappen, de herkomstvermelding en de driverrevisie in `tools/upstream.json` ongemoeid. EMHASS en de EMHASS-app kunnen onafhankelijk een onderhoudsvoorstel krijgen.

Beoordeel verschillen per wijziging. Noteer voor een afzonderlijk voorstel voor VitaPower NL de volgende gegevens.

1. Leg de oude en nieuwe broncommit vast. Vergelijk met de huidige NL-code en eerdere beoordelingen. Beschrijf welke fout nog optreedt of welke meetbare verbetering mogelijk is. Sla reeds aanwezige of minder goede oplossingen over.
2. Reproduceer het probleem of meet de uitgangssituatie met synthetische gegevens. Pas alleen de bruikbare wijziging toe in een afzonderlijke testversie. Herhaal exact dezelfde proef en rapporteer de uitkomsten voor en na.
3. Controleer ontbrekende en verkeerde bevestigingen, vrijgave en eigenaarschap, vermogensgrenzen, opstarten, meetgaten, aantallen Modbus-transacties en de oorspronkelijke geldigheidsduur. Behoud de licentie en beschrijf de herkomst van daadwerkelijk gebruikte code.
4. Vereis aantoonbare winst, geslaagde regressietests, installatie en herstel in een geïsoleerde Home Assistant en geslaagde projectcontroles. Bij twijfel blijft de NL-driver ongewijzigd.

Een nieuwe tag of een sneller antwoord in één losse proef is onvoldoende. Houd de beoordeling van een driverwijziging gescheiden van een EMHASS-release.

## Links in de versienotities

Vanaf 0.6.24 begint de GitHub-tag met `v`. Gebruik bijvoorbeeld `/blob/v0.6.24/docs/releases/0.6.24.md`. Het manifest en de bestandsnaam bevatten alleen het versienummer. Oudere links behouden de oorspronkelijke tag zonder `v`.

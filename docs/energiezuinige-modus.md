# Energiezuinige modus

**Laat de energiezuinige modus uit als je op automatische sturing of de back-upuitgang rekent.** Dit is een voorzorgsadvies. De instelling in Energy Life, een actieve slaapstand en hervatten na een lokale Modbus-opdracht zijn drie verschillende zaken.

## Wat zegt AlphaESS?

De [handleiding van AlphaESS](https://docs.alphaess.com/nl/apps/energy-life/use-energy-life/device-control/low-power-mode.html) beschrijft dat de omvormer na 30 minuten zonder belasting en zonder laad- of ontlaadvraag kan overschakelen op laag verbruik. Zowel de AC-uitgang als de back-upuitgang pauzeert. De melding **Low power operation** op het beginscherm geeft aan dat de toestand actief is.

De handleiding beschrijft wekken met de apparaatknop en waarschuwt dat wekken op afstand niet mogelijk is. Ook beschrijft ze dat het uitschakelen van de functie en opslaan de toestand beëindigt. In sommige versies van Energy Life staat dat het apparaat zo nodig vanzelf terugkeert naar normaal bedrijf. Welke vraag daarvoor voldoende is, en of een lokale Modbus-opdracht daarvoor volstaat, moet per toestel en firmware worden vastgesteld.

## Een waarneming beoordelen

Gebruik geen tweede Modbus-client. Laat de beveiligingen, vermogensgrenzen en bestaande regeling intact. Voer geen proef uit als de uitgangen iets moeten blijven voeden. Blijf in de buurt als je het gedrag observeert.

1. Noteer firmware en tijdstip van opslaan. Controleer de instelling opnieuw. Laat de gewone regeling een natuurlijk rustmoment doorlopen.
2. Noteer of de melding op het beginscherm werkelijk verscheen en wanneer. Een bevestigde opdracht van 0 W kan samengaan met actieve externe sturing. Een lager verbruik, ontbrekende meetwaarden of de ingeschakelde optie zijn op zichzelf onvoldoende bewijs.
3. Vergelijk bij de eerstvolgende normale vermogensvraag het actuele plan, de verstuurde opdracht, de Modbus-bevestiging, de eerste duidelijke AC-reactie en het stabiel gemeten vermogen. Bij een gewijzigd plan zonder opdracht is de proef onbeslist.
4. Houd handmatig wekken, een app-wijziging en het herstel van een netwerkstoring afzonderlijk bij. Met een meetgat of zonder bevestigde slaap blijft de oorzaak van het hervatten onzeker.
5. Herstel na de proef de instelling **Uit**, druk op **Opslaan** en controleer de werking. Blijft het apparaat in de slaapstand, volg dan de instructie van AlphaESS voor de apparaatknop. Controleer eerst of de besturing en metingen weer geldig zijn.

Deze integratie zet de optie niet zelf aan of uit. [Meetonderbrekingen beoordelen](meetonderbrekingen.md)

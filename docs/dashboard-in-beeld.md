# VitaPower 0.6.26 in beeld

[Waterkoker](#nul-op-de-meter) · [Accubediening](#accubediening) · [Praktijkproef](#praktijkproef) · [Sensoren](sensoren-in-beeld.md)

Klik op een afbeelding om die te vergroten. De illustraties en dashboardkaarten gebruiken voorbeeldwaarden. Onderaan staat een grafiek met echte metingen.

## Nul op de meter

[Speel de animatie af · 50 seconden](afbeeldingen/0.6.26/nom.gif)

De P1-meter ziet eerst dat het verbruik stijgt. Zolang de omvormer nog bijregelt, levert het net het verschil. In dit voorbeeld vraagt de waterkoker 1.500 W boven op de 600 W die het huis al verbruikt.

<p align="center">
  <a href="afbeeldingen/0.6.26/nom/01-nul-op-de-meter.png"><img src="afbeeldingen/0.6.26/nom/01-nul-op-de-meter.png" width="32%" alt="De accu dekt de huisvraag van 600 W"></a>
  <a href="afbeeldingen/0.6.26/nom/02-waterkoker-aan.png"><img src="afbeeldingen/0.6.26/nom/02-waterkoker-aan.png" width="32%" alt="De waterkoker trekt 1.500 W extra uit het net"></a>
  <a href="afbeeldingen/0.6.26/nom/03-accu-springt-bij.png"><img src="afbeeldingen/0.6.26/nom/03-accu-springt-bij.png" width="32%" alt="De accu levert 2.100 W aan het huis"></a>
</p>

Als de waterkoker afslaat, kan de accu kort terugleveren. De regeling kan het gevraagde vermogen verlagen zodra de metingen dat toelaten. Bij een overschot aan zonnestroom kan NOM de accu juist laden. De tijd op het scherm is leestijd. Hoe snel de accu reageert, hangt onder meer af van de omvormer.

<p align="center">
  <a href="afbeeldingen/0.6.26/nom/04-waterkoker-uit.png"><img src="afbeeldingen/0.6.26/nom/04-waterkoker-uit.png" width="32%" alt="De waterkoker slaat af en de accu levert kort terug"></a>
  <a href="afbeeldingen/0.6.26/nom/05-terugregelen.png"><img src="afbeeldingen/0.6.26/nom/05-terugregelen.png" width="32%" alt="De accu levert weer 600 W"></a>
  <a href="afbeeldingen/0.6.26/nom/06-zonneoverschot.png"><img src="afbeeldingen/0.6.26/nom/06-zonneoverschot.png" width="32%" alt="Van de 1.400 W zonnestroom gaat 800 W naar de accu"></a>
</p>

## Accubediening

[Speel de rondleiding af · 1 minuut](afbeeldingen/0.6.26/bediening.gif) · [Lees de uitleg over de dashboardkaarten](dashboard.md)

### Automatisch en NOM

**Automatisch** volgt het plan. In **NOM** gebruikt de accu overtollige zonnestroom om te laden en vult hij een tekort in huis aan. Als je terugschakelt, kan de ontlading doorlopen terwijl de regeling kort op een nieuw plan wacht.

<p align="center">
  <a href="afbeeldingen/0.6.26/bediening/01-automatisch.png"><img src="afbeeldingen/0.6.26/bediening/01-automatisch.png" width="32%" alt="Automatisch volgt het kwartierplan"></a>
  <a href="afbeeldingen/0.6.26/bediening/02-nom.png"><img src="afbeeldingen/0.6.26/bediening/02-nom.png" width="32%" alt="NOM gebruikt het zonneoverschot en vult een tekort aan"></a>
  <a href="afbeeldingen/0.6.26/bediening/03-terug-naar-automatisch.png"><img src="afbeeldingen/0.6.26/bediening/03-terug-naar-automatisch.png" width="32%" alt="Terug naar Automatisch met een nieuw plan"></a>
</p>

### Kwartierplan, laden en ontladen

Kies een kwartier om de prijs en het geplande vermogen te bekijken. In het laadvoorbeeld stopt de opdracht bij 80% of na 30 minuten, afhankelijk van wat het eerst gebeurt. In **Ontladen** vult de accu alleen het tekort aan. Een zonneoverschot gaat dan naar het net.

<p align="center">
  <a href="afbeeldingen/0.6.26/bediening/04-kwartierplan.png"><img src="afbeeldingen/0.6.26/bediening/04-kwartierplan.png" width="32%" alt="Het kwartierplan met prijzen en laadmomenten"></a>
  <a href="afbeeldingen/0.6.26/bediening/05-laden.png"><img src="afbeeldingen/0.6.26/bediening/05-laden.png" width="32%" alt="Tijdelijk laden tot 80% of maximaal 30 minuten"></a>
  <a href="afbeeldingen/0.6.26/bediening/06-ontladen.png"><img src="afbeeldingen/0.6.26/bediening/06-ontladen.png" width="32%" alt="Ontladen voor het eigen huisverbruik"></a>
</p>

### Rust, verkopen en reserve

**Rust** vraagt 0 W. Met **Verkopen** kun je kiezen om alleen het berekende overschot te verkopen. Bij **Reserve** stel je in hoeveel energie je wilt bewaren en wanneer de accu mag bijladen.

<p align="center">
  <a href="afbeeldingen/0.6.26/bediening/07-rust.png"><img src="afbeeldingen/0.6.26/bediening/07-rust.png" width="32%" alt="In Rust vraagt de regeling 0 W"></a>
  <a href="afbeeldingen/0.6.26/bediening/08-verkopen.png"><img src="afbeeldingen/0.6.26/bediening/08-verkopen.png" width="32%" alt="Verkopen met behoud van een buffer voor het huis"></a>
  <a href="afbeeldingen/0.6.26/bediening/09-reserve.png"><img src="afbeeldingen/0.6.26/bediening/09-reserve.png" width="32%" alt="De accureserve en het automatisch aanvullen instellen"></a>
</p>

## Praktijkproef

Bij deze wissel van **Ontladen** naar **Automatisch** op 29 december 2026 bleef de gevraagde ontlading **590 W**. De stippellijn is de opdracht. De blauwe punten tonen het gemeten AC-vermogen van zes seconden vóór tot twaalf seconden na de wissel. De elf waarden lagen tussen **587 en 592 W**.

<p align="center">
  <a href="afbeeldingen/0.6.26/bediening/10-praktijkproef.png"><img src="afbeeldingen/0.6.26/bediening/10-praktijkproef.png" width="65%" alt="Elf AC-metingen rond de standwissel van Ontladen naar Automatisch"></a>
</p>

Bij deze proef registreerde de regeling geen nulopdracht. De grafiek laat alleen de meetmomenten zien. Bij een andere proef was de ontlaadcontrole kort onbekend en koos de regeling voor rust. Ook als een nieuw plan te laat komt, kan de accu naar 0 W gaan.

[Meer over de standwissels in 0.6.26](releases/0.6.26.md) · [Bekijk de sensoren](sensoren-in-beeld.md) · [Terug naar het dashboard](../README.md#zo-ziet-het-dashboard-eruit)

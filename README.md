# Bunkerspot via HRI-200

Een script om bunkerspots (meldingen van actieve bunkers) te verwerken via een
Yaesu HRI-200 / WIRES-X-opstelling. Het script is bedoeld voor gebruik binnen
PABOTA (Dutch Bunkers On The Air) en maakt het eenvoudiger om actieve bunkers
en hun frequentie te delen met andere radiozendamateurs.

## Waar is dit script voor?

Tijdens een Bunkers On The Air-activatie is het belangrijk dat andere
operators snel kunnen zien welke bunker actief is en op welke frequentie.
Dit script ondersteunt dat proces door bunkerspot-informatie via een
HRI-200-opstelling te verwerken en beschikbaar te maken voor publicatie
of verdere verwerking.

Kort gezegd:

- Het script neemt bunkerspot-informatie in behandeling.
- Het script is bedoeld voor gebruik met een Yaesu HRI-200 en WIRES-X.
- Het resultaat is een spot die door andere bunkerjagers kan worden gebruikt.

> Let op: dit script vervangt geen geldende PABOTA- of BOTA-regels. Gebruik
> altijd de officiële richtlijnen en de juiste bunkeridentificatie.

## Hoe het werkt

De globale werking is als volgt:

1. Het script wordt gestart op de computer die met de HRI-200 is verbonden.
2. Bunkerspot-informatie wordt ingelezen of aangeleverd.
3. Het script verwerkt de gegevens en maakt daar een bruikbare spot van.
4. De spot wordt gepubliceerd of doorgegeven aan het gekozen kanaal.

Afhankelijk van de implementatie kan dit bijvoorbeeld een DX-cluster,
een lokaal bestand of een andere uitvoer zijn.

## Vereisten

- Een werkende Yaesu HRI-200-opstelling met WIRES-X.
- Een computer met een ondersteunde versie van Python.
- De benodigde Python-pakketten uit `requirements.txt`.
- Toegang tot de omgeving waarnaar de spots worden verstuurd.

## Configuratie

Pas `config.ini` aan op de eigen situatie. Denk hierbij aan:

- De seriële poort of het pad naar de HRI-200.
- De callsign en eventuele login-gegevens.
- De locatie of het adres van de spot-uitvoer.
- De frequentie, mode en bunkeridentificatie.

Gebruik geen echte wachtwoorden of API-sleutels in een publieke repository.
Plaats gevoelige gegevens in een lokaal configuratiebestand of in
omgevingsvariabelen.

## Gebruik

Start het script vanaf de opdrachtregel:

```bash
python bunkerspot.py
```

Of, als het script met argumenten werkt:

```bash
python bunkerspot.py --help
```

Een voorbeeld van een typische uitvoer:

```text
Bunker: B/PA-0123
Frequentie: 14.250 MHz
Mode: SSB
Spot verzonden naar: DX-cluster
```

## Uitvoer

Het script kan afhankelijk van de configuratie:

- Een spot tonen in de terminal.
- Een spot wegschrijven naar een logbestand.
- Een spot doorsturen naar een DX-cluster of andere spotvoorziening.

Controleer na het starten altijd of de spot correct is aangekomen.

## Probleemoplossing

### Het script vindt de HRI-200 niet

- Controleer of de HRI-200 correct is aangesloten.
- Controleer de seriële poort in `config.ini`.
- Sluit andere programma's af die dezelfde poort gebruiken.

### Er verschijnt geen spot

- Controleer de callsign en verbindingsgegevens.
- Controleer of de frequentie en mode geldig zijn.
- Bekijk de foutmelding in de terminal of het logbestand.

### De verbinding met WIRES-X werkt niet

- Controleer de internetverbinding.
- Controleer of WIRES-X actief is en correct is ingelogd.
- Herstart zowel de HRI-200 als het script.

## Projectstructuur

```text
bunkerspot_via_hri200/
├── bunkerspot.py          # Hoofdscript
├── config.example.ini     # Voorbeeldconfiguratie
├── requirements.txt       # Python-afhankelijkheden
├── README.md              # Deze uitleg
└── ...
```

Pas de bestandsnamen aan op de werkelijke inhoud van de repository.

## Bijdragen

Bijdragen zijn welkom. Open een issue voor bugs of ideeën, of dien een
pull request in met een duidelijke omschrijving van de wijziging.

## Licentie

Voeg hier de licentie toe die voor deze repository wordt gebruikt,
bijvoorbeeld MIT, GPL-3.0 of "Alle rechten voorbehouden".

## Contact

Project: Bunkerspot via HRI-200  
Auteur: PA3EFR  
Repository: https://github.com/PA3EFR/bunkerspot_via_hri200

## Disclaimer

Dit project is een hulpmiddel en geen officiële PABOTA- of BOTA-applicatie.
Gebruik het script op eigen verantwoordelijkheid en houd je aan de
geldende regels voor amateurradio en bunkeractivaties.

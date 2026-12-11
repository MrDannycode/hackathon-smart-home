# SmartHome Mega — citiri reale

Deschide `SmartHomeMega.ino` în Arduino IDE. Selectează **Arduino Mega or Mega
2560 / ATmega2560**, portul plăcii și apasă **Verify**, apoi **Upload**.
Bibliotecile necesare sunt **MFRC522**, **DHT sensor library by Adafruit** și
dependența **Adafruit Unified Sensor**. Serial: **115200 baud**.
Închide Serial Monitor înainte să pornești backendul: ambele folosesc același port.

## Conexiuni păstrate din varianta Daniel

| Componentă | Conexiune Mega |
| --- | --- |
| DHT11 DATA | D2 |
| PIR OUT | D3 |
| Releu lampă de alertă (lampa de pe hol) | D4 |
| Gaz AO | A0 |
| LED reprezentand releul ventilatorului | D7 |
| RC522 SDA/SS | D48 |
| RC522 RST | D49 |
| RC522 SPI | MOSI D51, MISO D50, SCK D52 |

RC522 folosește alimentare și semnale de 3,3 V; adaptează nivelurile semnalelor
Mega către RC522 conform modulului folosit. D53 este menținut ca ieșire pentru
funcționarea SPI în mod master.

Cardul `D32CB70C` (`ADMIN_UID`) deblochează editarea regulilor și setărilor în aplicație.
Cardul `23FF7CFA` (`DOOR_UID`) comandă releul încuietorii. Pentru alte cartele,
setează UID-urile distincte în sketch înainte de upload. După upload, folosește
backendul actualizat și reîncarcă pagina înainte de a scana cardul Admin.

Pentru un RC522 conectat direct la Raspberry Pi, configurează UID-urile prin
`RFID_ADMIN_UIDS` pentru editare și `RFID_AUTHORIZED_UIDS` pentru ușă.
Releul păstrează polaritatea din programul original: HIGH deblochează,
LOW încuie. Cardul autorizat deblochează; după îndepărtarea lui, reîncuierea
are loc implicit după 10 secunde. Durata poate fi reglată din interfață, între
1 și 120 de secunde. Comenzile `LOCK` și `UNLOCK` sunt păstrate.

Backendul transmite `DOOR_TIMEOUT=<secunde>`, iar Arduino confirmă valoarea prin
`door_unlock_seconds` în telemetrie. Durata se aplică și cronometrului în curs,
măsurată de la începutul lui. Valoarea este păstrată în baza de date a serverului
și retrimisă la reconectare; nu scriem repetat în EEPROM. În interfață, reglajul
se află în pagina de reguli, în formularul „Temporizări: hol și încuietoare”.

## LED integrat pentru testarea iluminatului

Butoanele **Living Light / Lumina din living** ?i **Hallway Light / Lumina din hol**
au st?ri independente, reprezentate de acela?i LED `LED_BUILTIN` (D13).
Pe extensia OSOYOO MEGA-IoT, indicatorul D13 urmeaz? aceea?i ie?ire.

| Living | Hol | Indicator D13 |
| --- | --- | --- |
| OFF | OFF | Stins |
| ON | OFF | O clipire de 200 ms la fiecare 2 secunde |
| OFF | ON | Dou? clipiri de 200 ms, separate de 200 ms, la fiecare 2 secunde |
| ON | ON | Aprins continuu |

Secven?a ?ncepe din nou c?nd se schimb? combina?ia. Implementarea folose?te
`millis()`, f?r? `delay()`, astfel ?nc?t senzorii, RFID-ul ?i comunica?ia continu?.
Backendul trimite `LIVING_LIGHT_ON`, `LIVING_LIGHT_OFF`, `HALLWAY_LIGHT_ON` sau
`HALLWAY_LIGHT_OFF`. Arduino raporteaz? booleenii `living_light` ?i `hallway_light`
ca st?ri logice, nu nivelul instantaneu al LED-ului; pauzele dintre clipiri nu
fac butoanele din interfa?? s? treac? pe OFF. Releul ?ncuietorii r?m?ne separat.

Pentru test, ?ncarc? aceast? versiune nou? de `SmartHomeMega.ino` pe Arduino ?i
actualizeaz? `hardware/sensors.py` pe Raspberry, apoi reporne?te backendul.
Firmware-ul anterior nu recunoa?te comenzile noi pentru lumini. Nu sunt necesare
biblioteci sau conexiuni suplimentare pentru indicatorul D13.

## Citiri și conexiune

- Telemetria este trimisă la 500 ms, independent de citirea DHT11 la 2 secunde.
- Temperatura și umiditatea sunt marcate valide numai după o citire DHT reușită.
  `climate_age_ms` este timpul de la ultima citire reală, nu de la ultima transmisie.
- După o citire DHT ratată se păstrează ultima citire reală maximum 5 secunde.
  Dacă nu există o citire reușită, valorile numerice de transport sunt marcate
  invalide și interfața afișează `--`.
- Backendul actualizat afișează „Arduino deconectat” după 2 secunde fără
  telemetrie validă și înlocuiește citirile cu `--` după 5 secunde.
- Evenimentele RFID nu țin loc de telemetrie a senzorilor.
- Gazul este citirea analogică AO, în unități ADC (0–1023), nu o măsurătoare ppm
  calibrată. O intrare analogică liberă și un PIR deconectat nu pot fi
  identificate sigur doar prin citirea pinului; validitatea lor presupune cablare corectă.

## Contactul fizic al ușii

Contactul nu era configurat în sketch-ul original, deci `DOOR_CONTACT_PIN`
este implicit `-1`, iar câmpul `door_open` nu este trimis. Interfața afișează `--`.
Starea încuietorii RFID nu este folosită pentru a deduce dacă ușa este deschisă.

Dacă există un contact magnetic, setează `DOOR_CONTACT_PIN` la intrarea lui
reală. Sketch-ul presupune contact între acea intrare și GND când ușa este
închisă, folosind `INPUT_PULLUP`: LOW = închisă, HIGH = deschisă.

Nu este necesară o bibliotecă ArduinoJson. Formatul existent și checksum-ul
pentru `temp`, `hum`, `gas`, `pir` sunt păstrate, cu câmpurile suplimentare
`temp_valid`, `hum_valid`, `climate_age_ms` și, opțional, `door_open`.

## LED-uri separate pentru celelalte patru lumini

| Lumina | Pin digital Mega | Comenzi seriale |
| --- | --- | --- |
| Bucatarie | D8 | `KITCHEN_LIGHT_ON` / `KITCHEN_LIGHT_OFF` |
| Dormitor | D9 | `BEDROOM_LIGHT_ON` / `BEDROOM_LIGHT_OFF` |
| Fata casei | D10 | `FRONT_LIGHT_ON` / `FRONT_LIGHT_OFF` |
| Gradina | D11 | `GARDEN_LIGHT_ON` / `GARDEN_LIGHT_OFF` |

Fiecare iesire este independenta: HIGH aprinde LED-ul, LOW il stinge.
Pentru LED-uri simple foloseste cate o rezistenta serie potrivita si GND comun;
pentru module LED foloseste conectorul de semnal, alimentare si GND al modulului.
La pornirea sau resetarea placii, cele patru LED-uri sunt stinse.
Holul si livingul pastreaza indicatorul D13 si comenzile existente.
Nu se adauga `delay()` sau temporizari blocante.

Toate cele sase butoane de lumini trimit acum comenzi backendului. Starea celor
patru iesiri noi este raportata in fiecare mesaj complet prin `kitchen_light`,
`bedroom_light`, `front_light`, `garden_light` (booleeni). Telemetria placii
corecteaza starea din aplicatie, inclusiv dupa reset. Incarca acest sketch pe
Mega, reporneste backendul si reincarca pagina cu Ctrl+F5 pentru testul fizic.

## Ventilator reprezentat prin LED pe D7

`fan_relay` reprezinta iesirea de ventilatie separata de incuietoare:
- `RELAY_ON` aprinde LED-ul de pe D7 (HIGH).
- `RELAY_OFF` stinge LED-ul de pe D7 (LOW).
- La pornire sau reset, iesirea D7 este oprita.
- `fan_relay: true/false` din telemetrie confirma starea iesirii catre interfata.

Butonul ventilatorului din bucatarie si regulile existente de temperatura/gaz
folosesc aceeasi iesire. Arduino nu actioneaza local ventilatorul pe baza gazului;
backendul aplica pragurile si timpul de oprire configurate. Un nivel mare de gaz
nu este tratat drept confirmare ca iesirea D7 s-a activat.
`LOCK` si `UNLOCK` controleaza doar D4, fara sa schimbe ventilatia.
LED-ul arata comanda de releu, nu confirma rotatia unui ventilator real.
Incarca din nou sketch-ul, inchide Serial Monitor si reporneste backendul.

## Lampa de alerta (releul de pe D4)

Releul de pe **D4**, legat la lampa de pe hol, nu mai urmeaza incuietoarea.
Acum este lampa de alerta. Incuietoarea a ramas logica: starea LOCKED/UNLOCKED,
cronometrul de reincuiere si comenzile `LOCK`/`UNLOCK` functioneaza in continuare,
dar nu mai actioneaza niciun pin (`DOOR_RELAY_PIN -1`). Confirmarea deblocarii se
aude pe boxa (vezi `docs/AUDIO_SETUP.md`). Daca legi din nou un releu separat
pentru incuietoare, seteaza `DOOR_RELAY_PIN` la pinul lui (de ex. 5).

Cat timp o alerta este activa (SOS, gaz, intrus, cadere etc.), lampa clipeste
lent: **800 ms aprinsa, 800 ms stinsa** (~37 comutari pe minut, sigur pentru
releu si bec). Pentru clipire mai rara, mareste `ALARM_LAMP_HALF_PERIOD_MS`. Clipirea se face pe Arduino cu `millis()`,
fara `delay()`, deci RFID-ul, senzorii si comunicatia continua normal.

| Element | Detaliu |
| --- | --- |
| Releu lampa IN | D4 (`ALARM_LAMP_PIN`) |
| Comenzi seriale | `ALARM_LAMP_ON` / `ALARM_LAMP_OFF` |
| Telemetrie | `alarm_lamp: true/false` (starea comandata, nu nivelul instantaneu) |
| Dupa pornire/reset | stinsa |

- Backendul trimite comanda la fiecare schimbare a alertei si o retrimite daca
  telemetria arata altceva (de exemplu dupa un reset al placii in timpul alertei).
- Oprirea alertei din interfata („Opreste alerta”) stinge lampa.
- **Polaritate:** multe module releu sunt active pe LOW. Daca lampa sta aprinsa
  cand nu e alerta, schimba `ALARM_LAMP_ON_LEVEL` din `HIGH` in `LOW` si reincarca sketch-ul.
- Lampa de 230 V se leaga doar prin contactele releului (COM/NO), niciodata direct la Arduino.

## Deblocarea ecranului cu cartela

Acelasi cititor RC522 trimite evenimentul de card (`rfid_uid`, `access`). Backendul
il inregistreaza in jurnal (`rfid_granted` / `rfid_denied`) si anunta interfata:

- Pe kiosk (ecranul local al Pi-ului), modul somn **nu** se mai deschide la atingere.
  Se deschide doar cu un card autorizat. Un card necunoscut afiseaza „Card neautorizat”.
- Ecranul porneste blocat la deschiderea paginii si revine singur in somn dupa
  2 minute fara atingeri (`KIOSK_AUTO_SLEEP_SECONDS`, 0 = niciodata).
- **PIN de rezerva** (card pierdut / Arduino deconectat): tineti apasat 3 secunde pe
  ecranul de somn si introduceti `REMOTE_PIN` (implicit `1234`, schimbati-l!). Limita: 5 incercari/minut.
- Alertele active apar pe ecranul blocat, dar detaliile se vad doar dupa deblocare.
- Cardul autorizat deblocheaza logic si incuietoarea (se anunta pe boxa).
- Dezactivare: `KIOSK_CARD_LOCK=0`. Telefoanele/browserele de la distanta nu sunt afectate.

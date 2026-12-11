# Boxa Bluetooth: setup pe Raspberry Pi

Sistemul audio (`hardware/audio.py`) redă sunete pe boxă la evenimentele casei:

| Eveniment | Ce se aude |
| --- | --- |
| Alarmă activă (SOS, gaz, intrus, cădere etc.) | sirenă în buclă până la „Oprește alerta” |
| Ușa descuiată (card, buton din aplicație) | „ding-dong”, apoi „Ușa a fost descuiată.” |
| Ușa reîncuiată (inclusiv automat după timp) | bip scurt, apoi „Ușa a fost încuiată.” |
| Card neautorizat | bâzâit scurt, apoi „Card neautorizat.” |
| SOS | „Alertă SOS. Ajutorul a fost anunțat.” (peste sirenă) |

Sunetele sunt generate automat în `data/sounds/` la prima pornire. Nu trebuie
fișiere audio și nici pachete Python noi. Mesajele vorbite apar doar dacă e
instalat `espeak-ng`. Fără el se aud doar tonurile.

Pe laptop (Windows) sunetele merg prin difuzoarele laptopului, pentru test.

---

## 1. Pachete pe Raspberry Pi

Pe Raspberry Pi OS Bookworm (desktop), PipeWire și Bluetooth sunt deja instalate.
Verifică și instalează ce lipsește:

```bash
sudo apt update
sudo apt install -y bluez pipewire pipewire-pulse wireplumber libspa-0.2-bluetooth \
                    pulseaudio-utils espeak-ng
```

- `pulseaudio-utils` aduce `paplay` (redarea) și `pactl` (lista ieșirilor).
- `espeak-ng` este pentru mesajele vorbite în română. E opțional.

Repornește după instalare: `sudo reboot`.

## 2. Împerecherea boxei (o singură dată)

Pune boxa în modul de împerechere (de obicei ții apăsat butonul Bluetooth până clipește).

```bash
bluetoothctl
```

În consola `bluetoothctl`:

```
power on
agent on
default-agent
scan on
```

Așteaptă să apară boxa, de exemplu `Device 12:34:56:78:9A:BC JBL Go 3`, apoi:

```
scan off
pair 12:34:56:78:9A:BC
trust 12:34:56:78:9A:BC
connect 12:34:56:78:9A:BC
quit
```

`trust` face ca boxa să se reconecteze singură după repornire.

## 3. Verifică sunetul

```bash
pactl list short sinks
```

Trebuie să apară o ieșire `bluez_output.12_34_56_78_9A_BC...`. Dacă nu e
implicită, setează-o:

```bash
pactl set-default-sink bluez_output.12_34_56_78_9A_BC.1   # numele exact din lista de mai sus
paplay /usr/share/sounds/alsa/Front_Center.wav
espeak-ng -v ro "Test boxă"
```

## 4. Configurarea serverului

Variabile de mediu (toate opționale):

| Variabilă | Implicit | Rol |
| --- | --- | --- |
| `AUDIO_ENABLED` | `1` | `0` oprește complet sunetul |
| `AUDIO_VOLUME` | `80` | volum 0–100 |
| `AUDIO_BT_MAC` | gol | MAC-ul boxei. Serverul o reconectează singur dacă a adormit (verifică la 30 s) |
| `AUDIO_SINK` | gol | numele ieșirii din `pactl list short sinks`. Gol = ieșirea implicită |

Exemplu de pornire:

```bash
export AUDIO_BT_MAC=12:34:56:78:9A:BC
export AUDIO_VOLUME=90
python -m backend.main
```

> **Important:** pornește serverul ca utilizatorul desktop (de ex. `pi`), **nu cu `sudo`**.
> PipeWire rulează în sesiunea utilizatorului. Ca root, serverul nu vede boxa Bluetooth.
> Dacă îl rulezi ca serviciu systemd, folosește un serviciu de utilizator
> (`systemctl --user`) sau `User=pi` plus `Environment=XDG_RUNTIME_DIR=/run/user/1000`.

## 5. Test din aplicație

În tabul **Securitate**, cardul **Boxă** arată starea și are trei butoane:
**Sunet ușă**, **Test voce**, **Sirenă**.

| Stare afișată | Ce înseamnă |
| --- | --- |
| Pregătită (cu voce) | totul e în regulă |
| Pregătită | merge, dar fără voce: instalează `espeak-ng` |
| Bluetooth deconectat | boxa e oprită sau nu e împerecheată (`AUDIO_BT_MAC` setat) |
| Indisponibilă | nu s-a găsit `paplay`/`aplay`: instalează `pulseaudio-utils` |
| Dezactivată | `AUDIO_ENABLED=0` |

API: `GET /api/audio` (stare) și `POST /api/audio/test` cu `{"sound": "chime" | "siren" | "denied" | "ok" | "speech"}`.

## Probleme frecvente

- **Nu se aude nimic, dar starea e „Pregătită”**: ieșirea implicită nu e boxa.
  Rulează `pactl set-default-sink ...` (pasul 3) sau setează `AUDIO_SINK`.
- **Primul sunet se taie la început**: unele boxe „adorm” și pierd prima jumătate
  de secundă. E normal. Sirena se repetă, deci se aude oricum.
- **Boxa se deconectează des**: setează `AUDIO_BT_MAC`. Serverul încearcă singur
  `bluetoothctl connect`.
- **Erori în log de la `paplay`**: rulează manual `paplay data/sounds/chime.wav`
  ca același utilizator ca serverul și citește mesajul.

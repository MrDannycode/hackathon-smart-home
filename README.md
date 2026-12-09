# SmartHome Hub — 48-Hour Hackathon Prototype

Modular Smart Home hub built for **Raspberry Pi 4 (4GB RAM, 7-inch 800×480 touchscreen, Pi HD Camera, GPIO/I2C sensors & relays)** with automatic laptop simulation fallback.

See [AGENTS.md](./AGENTS.md) for module ownership boundaries and the shared REST/WebSocket data contract.

## Quick Start (Development Laptop)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m backend.main
```

Open `http://127.0.0.1:8000` in your browser.

## Raspberry Pi 4 Deployment

```bash
sudo apt update && sudo apt install -y python3-picamera2 python3-lgpio
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install -r requirements-rpi.txt
python -m backend.main
```

### Optional Remote PIN Protection
When exposing port `8000` outside your LAN (e.g. via tunnel):

```bash
ENABLE_REMOTE_PIN=true REMOTE_PIN=1234 python -m backend.main
```

Local kiosk requests (`127.0.0.1` / `::1`) bypass the PIN automatically, while remote clients must authenticate via the 4-digit PIN keypad (`POST /api/login`, rate-limited to 5 attempts/minute per IP).

## Running Tests

```bash
pytest -v
```

## Physical sensor indicators

The five dashboard indicators show only physical readings. Simulation remains
available for development and automation tests but does not populate these cards.
Missing readings are JSON `null` and display as `--`, including missing door
contact telemetry (it does not imply a closed door).

`SystemSnapshot.sensor_connection` reports `source` (`arduino`, `gpio`, or
`unavailable`), `connected`, `telemetry_age_seconds`, and a
`sensor_age_seconds` map. Arduino is considered disconnected after 2 seconds
without valid checksummed sensor telemetry. Previous physical readings remain
visible until 5 seconds after their sample; then they become `null`. RFID events,
invalid packets and browser WebSocket traffic do not refresh this timer.
The browser also advances these timers when the server connection is lost.

Arduino firmware must include boolean `temp_valid` and `hum_valid`, plus
`climate_age_ms` (milliseconds since the last successful DHT reading), alongside
the existing `temp`, `hum`, `gas`, `pir` and `sig` fields. These fields distinguish
real samples from firmware defaults and repeated stale climate readings.
Older firmware still supplies gas/PIR readings, but its climate numbers are
hidden until firmware is updated. An optional boolean `door_open` supplies the
physical door-contact state; RFID lock state is a separate device state.
GPIO gas digital threshold input alone does not provide a numeric gas reading.

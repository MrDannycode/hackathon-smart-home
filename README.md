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

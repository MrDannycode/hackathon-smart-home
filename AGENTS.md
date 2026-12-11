# AGENTS.md — Smart Home Hackathon Architecture & Data Contract

This document defines the architecture, module boundaries, security invariants, and shared JSON/WebSocket data contract so a 5-person team (and parallel AI agents) can work independently across `backend/`, `frontend/`, and `hardware/`.

---

## 1. Core Architectural Invariants

1. **Single-Port Entry Point (`0.0.0.0:8000`)**
   - FastAPI serves everything from one origin:
     - REST API: `/api/...`
     - WebSocket: `/ws`
     - MJPEG Video Stream: `/video_feed`
     - Snapshot Images: `/api/snapshots/{filename}`
     - Static Frontend: `/` (mounted last via `StaticFiles(directory="frontend", html=True)`)
   - Never introduce a separate dev server port, CORS wildcard workarounds, or external CDNs.

2. **Zero-Build Offline Frontend (`frontend/`)**
   - Strictly Alpine.js + Tailwind CSS browser bundle + vanilla JS/CSS.
   - **Forbidden:** Node.js, `npm`, React, Vue, Vite, webpack, or external CDN `<script>`/`<link>` tags.
   - All vendor bundles live in `frontend/vendor/` (`alpine.min.js`, `tailwind.min.js`).
   - **XSS Rule:** Always bind dynamic sensor values, logs, device labels, and timestamps with `x-text` (never `x-html`).
   - **Network-Agnostic Client:** Never hardcode `localhost`, `127.0.0.1`, or LAN IPs in `frontend/app.js`. Use relative paths (`/api/...`, `/video_feed`) and build the WebSocket URL dynamically from `window.location.protocol` (`wss:` for `https:`, `ws:` otherwise) and `window.location.host`.

3. **Hardware Abstraction & Logical Device IDs (`hardware/`)**
   - Never expose raw GPIO pin numbers in REST payloads, WebSocket frames, SQLite tables, or frontend code.
   - Only use logical device IDs validated by Pydantic:
     - `living_light`
     - `hallway_light`
     - `kitchen_light`
     - `bedroom_light`
     - `front_light`
     - `garden_light`
     - `fan_relay`
     - `door_lock`
   - Internal GPIO/I2C pin mappings stay strictly private inside `hardware/sensors.py`.
   - Must run seamlessly on both Raspberry Pi 4 (Linux ARM + `gpiozero`/`adafruit_dht`/`Picamera2`) and development laptops (macOS/Windows/x86 Linux fallback simulators + OpenCV/synthetic camera).

4. **Remote Security & Session Enforcement (`backend/auth.py`)**
   - `ENABLE_REMOTE_PIN` (default `False`) and 4-digit `REMOTE_PIN` (default `"1234"`), configurable via environment variables or `backend/config.py`.
   - When `ENABLE_REMOTE_PIN = True`:
     - Direct loopback requests (`127.0.0.1` or `::1` without an external `X-Forwarded-For`) bypass authentication for the wall-mounted 7-inch kiosk.
     - External IPs must authenticate via `POST /api/login` (rate-limited to **5 attempts / 60s per IP**) which sets an `HttpOnly; SameSite=Strict` signed session cookie (`smarthome_session`).
     - Auth is enforced across protected `/api/...` routes, `/ws` (rejected before `accept()` if unauthorized), `/video_feed`, and `/api/snapshots/{filename}`.

---

## 2. Module Boundaries (Team Ownership)

| Directory / File | Owner Role | Responsibilities | Forbidden Crossings |
|---|---|---|---|
| `hardware/sensors.py` | Hardware Engineer | Auto-detect Pi vs. laptop; GPIO/I2C drivers; realistic background simulator; thread-safe sensor reads & logical relay writes. | Must NOT import FastAPI, SQLite, or HTTP types. |
| `hardware/camera.py` | Vision / Camera Engineer | `Picamera2` -> `cv2.VideoCapture(0)` -> synthetic frame fallback; JPEG encoding; motion detection hook; snapshot saving to `data/snapshots/`. | Must NOT manage WebSockets or HTTP cookies. |
| `backend/config.py` & `models.py` | API Architect | Env settings + canonical Pydantic v2 schemas (`SystemMode`, `DeviceId`, `SystemSnapshot`, etc.). | Pure config/schemas; no I/O side effects. |
| `backend/database.py` & `rules.py` | Backend / Automation Engineer | SQLite persistence (events, rules, system mode) and automation rule evaluation engine. | Must NOT touch raw GPIO pins directly; call `hardware` interface. |
| `backend/auth.py`, `ws_manager.py`, `main.py` | Platform / Security Engineer | Cookie auth + IP rate limiter, WebSocket hub, asyncio 1Hz loop, FastAPI route wiring, static mount. | Must NOT duplicate business rules or UI logic. |
| `frontend/index.html`, `app.js`, `styles.css` | Frontend / Kiosk UI Engineer | 800x480 touchscreen kiosk + mobile responsive UI, Alpine state store, WS reconnect, PIN keypad modal. | Must NOT use `x-html`, Node/npm, or hardcoded hostnames. |

---

## 3. Hardware Interface Contract (`hardware/`)

### `hardware.sensors.HardwareManager`
```python
class HardwareManager:
    @property
    def is_simulation(self) -> bool: ...
    def read_sensors(self) -> dict[str, float | bool]:
        # Returns:
        # {
        #   "temperature": float,     # °C (e.g. 23.4)
        #   "humidity": float,        # % RH (e.g. 48.2)
        #   "gas_level": float,       # ppm / AQI index (e.g. 115.0)
        #   "motion_detected": bool,  # PIR sensor state
        #   "door_open": bool,        # Magnetic reed switch state
        # }
    def get_devices(self) -> dict[str, bool]:
        # Returns:
        # {
        #   "living_light": bool,
        #   "hallway_light": bool,
        #   "kitchen_light": bool,
        #   "bedroom_light": bool,
        #   "front_light": bool,
        #   "garden_light": bool,
        #   "fan_relay": bool,
        #   "door_lock": bool,        # True = locked, False = unlocked
        # }
    def set_device(self, device_id: str, state: bool) -> dict[str, bool]: ...
    def trigger_simulation(self, event: str, value: float | bool | None = None) -> None: ...
    def close(self) -> None: ...
```

### `hardware.camera.CameraManager`
```python
class CameraManager:
    @property
    def backend_name(self) -> str: ...  # "picamera2" | "opencv" | "synthetic"
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def get_jpeg_frame(self) -> bytes: ...
    def check_motion(self) -> bool: ...
    def capture_snapshot(self, prefix: str = "alert") -> str | None:
        # Saves JPEG into snapshot_dir and returns relative filename (e.g. "alert_20261209_120000_ab12.jpg")
```

---

## 4. Shared REST & WebSocket Data Contract

### Canonical Enums & IDs
- **System Modes (`SystemMode`)**: `"home"` (Acasă), `"away"` (Plecat), `"night"` (Noapte)
- **Logical Devices (`DeviceId`)**: `"living_light"`, `"hallway_light"`, `"kitchen_light"`, `"bedroom_light"`, `"front_light"`, `"garden_light"`, `"fan_relay"`, `"door_lock"`
- **Event Severities**: `"info"`, `"warning"`, `"critical"`
- **Automation Rule IDs**:
  - `"auto_fan_high_temp"` (default enabled, threshold `28.0` °C)
  - `"away_motion_alarm"` (default enabled)
  - `"away_door_alarm"` (default enabled)
  - `"gas_leak_alert"` (default enabled, threshold `300.0` ppm)
  - `"night_hallway_motion"` (default enabled)

### REST Endpoints
| Method & Path | Auth Required | Request Body | Response JSON |
|---|---|---|---|
| `GET /api/health` | No | — | `{"status": "ok", "hardware_mode": "simulation" \| "raspberry_pi", "camera_backend": "..."}` |
| `GET /api/auth/status` | No | — | `{"remote_pin_enabled": bool, "is_local": bool, "authenticated": bool}` |
| `POST /api/login` | No (rate-limited 5/min/IP) | `{"pin": "1234"}` | `{"authenticated": true}` (sets `HttpOnly; SameSite=Strict` cookie) |
| `POST /api/logout` | No | — | `{"authenticated": false}` (clears cookie) |
| `GET /api/status` | Yes | — | `SystemSnapshot` (see below) |
| `POST /api/mode` | Yes | `{"mode": "home" \| "away" \| "night"}` | `{"mode": "...", "alarm_active": bool}` |
| `POST /api/devices/{device_id}` | Yes | `{"state": bool}` | `{"device_id": "...", "state": bool, "devices": {...}}` |
| `POST /api/alarm/reset` | Yes | — | `{"alarm_active": false}` |
| `GET /api/rules` | Yes | — | `{"rules": [AutomationRule, ...]}` |
| `PUT /api/rules/{rule_id}` | Yes | `{"enabled": bool, "threshold"?: float}` | `AutomationRule` |
| `GET /api/events?limit=50` | Yes | — | `{"events": [SecurityEvent, ...]}` |
| `POST /api/events/ack` | Yes | — | `{"acknowledged": int}` |
| `POST /api/camera/snapshot` | Yes | — | `{"snapshot": "manual_....jpg", "event": SecurityEvent}` |
| `GET /api/snapshots/{filename}` | Yes | — | `image/jpeg` binary |
| `POST /api/simulate` | Yes | `{"event": "motion" \| "door" \| "temp_spike" \| "gas_spike" \| "fall" \| "inactivity" \| "reset", "value"?: float}` | `{"ok": true, "sensors": SensorReadings}` |
| `GET /video_feed` | Yes | — | `multipart/x-mixed-replace; boundary=frame` |

### `SystemSnapshot` Schema
```json
{
  "timestamp": "2026-12-09T12:00:00Z",
  "mode": "home",
  "alarm_active": false,
  "hardware_mode": "simulation",
  "camera_backend": "synthetic",
  "sensors": {
    "temperature": 23.4,
    "humidity": 48.2,
    "gas_level": 115.0,
    "motion_detected": false,
    "door_open": false
  },
  "devices": {
    "living_light": false,
    "hallway_light": false,
    "kitchen_light": false,
    "bedroom_light": false,
    "front_light": false,
    "garden_light": false,
    "fan_relay": false,
    "door_lock": true
  },
  "rules": [
    {
      "id": "auto_fan_high_temp",
      "name": "Auto Fan on High Temp",
      "description": "Turn on fan relay when temperature exceeds threshold",
      "enabled": true,
      "threshold": 28.0,
      "unit": "°C"
    }
  ],
  "recent_events": []
}
```

### `SecurityEvent` Schema
```json
{
  "id": 1,
  "timestamp": "2026-12-09T12:00:00Z",
  "event_type": "motion_alert",
  "severity": "critical",
  "message": "Motion detected while system is in Away mode",
  "snapshot_filename": "alert_20261209_120000_ab12.jpg",
  "mode_at_event": "away",
  "acknowledged": false
}
```

### WebSocket `/ws` Messages (Server -> Client)
1. **Initial & Periodic State Broadcast (`state_update`)**:
   ```json
   {
     "type": "state_update",
     "data": { ...SystemSnapshot... }
   }
   ```
2. **Immediate Alert Notification (`security_event`)**:
   ```json
   {
     "type": "security_event",
     "data": { ...SecurityEvent... },
     "alarm_active": true
   }
   ```
3. **Keepalive (`pong`)**:
   - Client may send `{"type": "ping"}`; server responds `{"type": "pong"}`.

## 5. Fall / Inactivity Monitoring & SOS (added)

**Privacy:** `hardware/vision.py` (`ActivityAnalyzer`) works on small grayscale frames in RAM only. No frame is stored or sent. It exposes metadata only. It is an indicator for demos and care support, **not a medical device**; thresholds need calibration on the real camera.

`SystemSnapshot.camera_meta` (also in `/api/status` and WS `state_update`):

```json
{"person_detected": true, "motion_level": 0.0, "inactivity_seconds": 7.5,
 "posture": "none | upright | bent | lying", "fall_alert": false, "simulated": false}
```

| Item | Details |
|---|---|
| Rule `fall_alert` | Critical `fall_alert` event + alarm when `camera_meta.fall_alert` is true. 60 s cooldown. No snapshot is attached, on purpose. |
| Rule `inactivity_alert` | Threshold in minutes (default 30; 20 s in demo mode). `warning` at the limit, `critical` + alarm at 2x. Only at home/night. |
| `POST /api/sos` (auth) | Sets the alarm, creates a critical `sos_emergency` event, notifies Telegram, broadcasts. Returns `{"ok": true, "alarm_active": true, "event": SecurityEvent}`. |
| `POST /api/simulate` | `fall` runs a simulated person (stands, then lies down) through the real pipeline; `inactivity` forces idle time for ~90 s; `reset` clears both. |
| Telegram | `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` come **only** from the environment. Never hardcode them. |

## 6. Speaker / Audio (added)

`hardware/audio.py` (`AudioManager`) plays generated WAV tones (and Romanian speech through `espeak-ng` when installed) on the default output. On the Pi this is a Bluetooth speaker through PipeWire. Siren loops while `alarm_active`. The backend also announces lock changes and denied cards. `GET /api/audio` returns status and `POST /api/audio/test` (`{"sound": "chime|siren|denied|ok|speech"}`) plays a sound; both require auth. Env: `AUDIO_ENABLED`, `AUDIO_VOLUME`, `AUDIO_SINK`, `AUDIO_BT_MAC`. Tests force `AUDIO_ENABLED=0`. Setup: `docs/AUDIO_SETUP.md`.

The Mega's D4 relay now drives the blinking alarm lamp. `door_lock` is logical only on the Mega (`DOOR_RELAY_PIN -1`).

Frontend: the app name and tagline live in `brand` (`frontend/app.js`). The logo is the `#logo-nido` symbol in `index.html`; per-theme colors are `--logo-*` tokens and the background waves are `--wave-1/2` in `styles.css`.

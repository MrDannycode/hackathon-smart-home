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
sudo apt update && sudo apt install -y python3-picamera2 python3-opencv python3-numpy python3-lgpio
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install -r requirements-rpi.txt
python -m backend.main
```

Camera check: `rpicam-hello --list-cameras` must list the camera, and
`curl -s localhost:8000/api/health` must report `"camera_backend":"picamera2"`.
If the server logs `Picamera2 unavailable: ...`, the reason is in that line.
Only one process can use the CSI camera at a time (stop `rpicam-*` first).
Mounted upside down? Start with `CAMERA_HFLIP=1 CAMERA_VFLIP=1`.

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

## Hallway automation and door timeout

The Rules tab includes a timing form saved in SQLite. Hallway motion (PIR or a
fresh physical camera frame with motion) turns on the hallway light in Home,
Night and Away modes. The default inactivity timeouts are 60, 30 and 30 seconds
respectively. New detections restart the countdown. Manually turning the hallway
light on starts its inactivity countdown; manually turning it off suppresses
automatic activation for 30 seconds by default. Living-room lighting remains
manual. The existing night-light rule switch controls activation in Night mode.
Away alarms and snapshots are independent of the lighting timeout.

The serial reader latches PIR detections until the rules loop consumes them
(maximum age 2 seconds), so a HIGH/LOW pair received between 1 Hz evaluations
still activates the light once. Dashboard sensor readings keep the actual
current PIR level. Lighting events identify PIR, camera, or both as the source.

If an expected motion source stops reporting, inactivity timing pauses. Stored
PIR motion and stale/synthetic camera frames are excluded from physical motion
evaluation. This is motion detection, not a person-recognition model.

Protected `GET /api/settings` and `PUT /api/settings` read/save these settings:

```json
{
  "hallway_home_seconds": 60,
  "hallway_night_seconds": 30,
  "hallway_away_seconds": 30,
  "hallway_manual_off_seconds": 30,
  "door_unlock_seconds": 10
}
```

Light timing fields accept integer seconds from 1 to 3600; manual-OFF suppression
also accepts zero to disable the pause. Door unlock timing
accepts 1 to 120 seconds. PUT supplies the full settings object; omitted fields
take their defaults. `SystemSnapshot.automation_settings` contains saved values;
`door_unlock_seconds_applied` reports confirmation from the connected hardware.
Edits in progress are preserved when WebSocket snapshots arrive.

Upload the updated `Arduino/SmartHomeMega/SmartHomeMega.ino` to use the configurable
door timeout. The backend sends `DOOR_TIMEOUT=<seconds>` and retries every two
seconds until Arduino reports `door_unlock_seconds` in valid telemetry. Saved
configuration is reapplied after Arduino restarts/reconnects; firmware EEPROM is
not modified. With RFID, the relock timer starts after the authorized card is
removed. A manual `UNLOCK` starts the timer if no authorized card is present.
Changing the duration also affects a running Arduino relock timer, measured from
its original start. This controls the lock, not the physical door position.

### Gas ventilation recovery

Gas ventilation switches off after eight consecutive seconds of valid readings
strictly below the configured gas threshold, after a gas-triggered ventilation
event. A renewed exceedance, equality with the threshold, or missing/stale gas
readings resets the recovery timer. The fan stays on if the enabled temperature
rule still demands cooling; losing temperature readings does not cancel an
already established cooling demand. Manual fan operation without a gas event is
unchanged. Stopping ventilation does not reset the security alarm. This eight-
second recovery time applies in both normal and demonstration modes.

### Demonstration mode

The Rules tab has an **Activează mod test** toggle; the header shows **MOD TEST**
while enabled. Test mode uses hallway inactivity times of 10 seconds in Home,
5 seconds in Night/Away, a 5-second door unlock timeout and **zero manual-OFF
suppression**. Thus, ongoing or new motion can turn the hallway light back on
at the next evaluation even immediately after a manual OFF command. It does
not simulate sensors or bypass alarms/authentication.

Protected `PUT /api/demo` accepts `{"enabled": true}` or `{"enabled": false}`.
The choice is persisted separately from the normal settings. Snapshots include
`demo_mode` and `effective_automation_settings`; door timeout confirmation is
compared with the effective value. Turning test mode off restores the saved
normal settings and resynchronizes the door timeout with Arduino. Normal-setting
inputs are disabled during test mode. Manual-OFF suppression can also be set to
zero in normal settings to disable that pause outside test mode.

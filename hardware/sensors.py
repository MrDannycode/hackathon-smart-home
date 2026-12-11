"""Hardware abstraction for sensors, relay actuators, and RFID access control.

Supports three runtime backends behind the unified `HardwareManager` contract:
1. Arduino Mega USB Serial JSON bridge (115200 baud) attached to Raspberry Pi 4
   (handling DHT11, OSYOO PIR, OSYOO Gas A0, NO/COM/NC Relay, and RC522 RFID).
2. Direct Raspberry Pi 4 GPIO / I2C / SPI drivers (`gpiozero`, `adafruit_dht`,
   `smbus2`, `mfrc522`) when no Arduino Serial bridge is present.
3. Physics-aware software simulator fallback on development laptops.

Raw GPIO/Serial pin mappings are strictly private to this module.
"""

from __future__ import annotations

import json
import logging
import math
import os
import platform
import random
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

LIGHT_DEVICE_IDS = (
    "living_light", "hallway_light", "kitchen_light",
    "bedroom_light", "front_light", "garden_light",
)
LOGICAL_DEVICE_IDS = (*LIGHT_DEVICE_IDS, "fan_relay", "door_lock")

# Private GPIO/I2C/SPI mapping for Raspberry Pi 4 direct wiring (BCM numbering).
# Note: When sensors/relay/RC522 are wired to the Arduino Mega USB bridge,
# the Mega handles pins internally (DHT11=D2, PIR=D3, Relay=D4, Gas=A0, RC522=50-53/RST 5).
# Never expose raw pin numbers outside hardware/.
_GPIO_PIN_MAP: dict[str, int] = {
    "living_light": 17,     # Physical pin 11 -> Relay CH1 (NO/COM/NC)
    "hallway_light": 27,    # Physical pin 13 -> Relay CH2 (NO/COM/NC)
    "fan_relay": 22,        # Physical pin 15 -> Relay CH3 (NO/COM/NC)
    "door_lock": 23,        # Physical pin 16 -> Relay CH4 (NO/COM/NC)
    "pir_sensor": 24,       # Physical pin 18 -> OSYOO PIR OUT
    "door_sensor": 26,      # Physical pin 37 -> Magnetic reed switch (avoids RC522 RST on BCM 25)
    "dht_pin": 4,           # Physical pin 7  -> DHT11 DATA
    "gas_digital_pin": 16,  # Physical pin 36 -> OSYOO Gas/Smoke DO (LM393 digital fallback)
    "gas_i2c_bus": 1,       # Physical pins 3 (BCM 2 SDA) & 5 (BCM 3 SCL)
    "gas_i2c_addr": 0x48,   # ADS1115 / PCF8591 default I2C address for OSYOO Gas AO
    "rfid_spi_bus": 0,      # SPI0: MOSI=BCM 10 (pin 19), MISO=BCM 9 (pin 21), SCLK=BCM 11 (pin 23)
    "rfid_spi_dev": 0,      # SPI0 CE0 = BCM 8 (pin 24) -> RC522 SDA/SS
    "rfid_rst": 25,         # Physical pin 22 -> RC522 RST
}

_DHT_MIN_INTERVAL_SEC = 2.0
_DHT11_TEMP_MIN = 0.0
_DHT11_TEMP_MAX = 50.0
_DHT11_HUM_MIN = 15.0
_DHT11_HUM_MAX = 95.0

_RFID_POLL_INTERVAL_SEC = 0.15
_ARDUINO_SIG_KEY = 0x5A
_ARDUINO_RECONNECT_SEC = 1.0
_ARDUINO_TELEMETRY_TIMEOUT_SEC = 5.0


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("Invalid float for %s=%r; using default %s", name, raw, default)
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw, 0)
    except ValueError:
        logger.warning("Invalid integer for %s=%r; using default %s", name, raw, default)
        return default


def _parse_authorized_uids(raw: str) -> set[str]:
    uids: set[str] = set()
    for token in raw.split(","):
        cleaned = token.strip().upper().replace(":", "").replace("-", "").replace(" ", "")
        if cleaned:
            uids.add(cleaned)
    return uids


def detect_raspberry_pi() -> bool:
    """Detect whether the process is running on Raspberry Pi ARM hardware."""
    override = os.getenv("SIMULATION_MODE", "").strip().lower()
    if override in {"1", "true", "yes"}:
        return False
    if override in {"0", "false", "no"}:
        return True

    if platform.system() != "Linux":
        return False
    if platform.machine() not in {"aarch64", "armv7l", "armv6l"}:
        return False

    model_path = Path("/proc/device-tree/model")
    if model_path.exists():
        try:
            model_text = model_path.read_text(errors="ignore").lower()
            if "raspberry pi" in model_text:
                return True
        except OSError:
            pass
    return False


class HardwareManager:
    """Unified thread-safe interface for Smart Home sensors and actuators."""

    def __init__(self, simulation_mode: bool | None = None) -> None:
        self._lock = threading.RLock()
        # Only successful physical readings may populate the sensor UI.
        self._real_values: dict[str, float | bool] = {}
        self._real_read_at: dict[str, float] = {}
        self._last_telemetry_at: float | None = None
        self._pending_pir_motion_at: float | None = None
        self._door_timeout_applied: int | None = None
        self._door_timeout_last_sent: tuple[int, float] | None = None
        # Alarm lamp (blinking relay on the Mega). Desired state comes from the
        # backend; the Arduino confirms it in telemetry so a board reset is healed.
        self._alarm_lamp_desired = False
        self._alarm_lamp_reported: bool | None = None
        self._alarm_lamp_last_sent: tuple[bool, float] | None = None
        # Card scans waiting for the backend loop (kiosk unlock + event log).
        self._card_scans: deque[dict[str, Any]] = deque(maxlen=20)
        self._arduino_port_override = os.getenv("ARDUINO_SERIAL_PORT", "").strip()
        if simulation_mode is None:
            self._is_pi = detect_raspberry_pi() or bool(self._arduino_port_override)
        else:
            self._is_pi = not simulation_mode

        self._devices: dict[str, bool] = {
            "living_light": False,
            "hallway_light": False,
            "kitchen_light": False,
            "bedroom_light": False,
            "front_light": False,
            "garden_light": False,
            "fan_relay": False,
            "door_lock": True,
        }

        # Arduino Mega USB Serial bridge config
        self._arduino_baud = _env_int("ARDUINO_BAUD_RATE", 115200)
        self._arduino_verify_sig = _env_bool("ARDUINO_VERIFY_SIG", True)
        relay_dev = os.getenv("ARDUINO_RELAY_DEVICE", "fan_relay").strip()
        self._arduino_relay_device = (
            relay_dev if relay_dev in LOGICAL_DEVICE_IDS else "fan_relay"
        )
        self._arduino_gas_scale = _env_float("ARDUINO_GAS_SCALE", 1.0)
        self._arduino_gas_offset = _env_float("ARDUINO_GAS_OFFSET", 0.0)

        # Direct RPi4 GPIO/I2C/SPI calibration parameters (env-overridable)
        self._relay_active_high = _env_bool("RELAY_ACTIVE_HIGH", False)
        self._door_lock_inverted = _env_bool("DOOR_LOCK_INVERTED", True)
        self._temp_offset = _env_float("DHT_TEMP_OFFSET", 0.0)
        self._humidity_offset = _env_float("DHT_HUMIDITY_OFFSET", 0.0)
        self._pir_warmup_sec = max(0.0, _env_float("PIR_WARMUP_SEC", 0.0))
        self._pir_hold_sec = max(0.0, _env_float("PIR_HOLD_SEC", 0.0))
        self._gas_adc_type = os.getenv("GAS_ADC_TYPE", "ads1115").strip().lower() or "ads1115"
        self._gas_i2c_addr = _env_int("GAS_I2C_ADDR", _GPIO_PIN_MAP["gas_i2c_addr"])
        self._gas_baseline_volts = max(0.05, _env_float("GAS_BASELINE_VOLTS", 0.6))
        self._gas_max_volts = max(self._gas_baseline_volts + 0.2, _env_float("GAS_MAX_VOLTS", 3.3))
        self._gas_do_active_low = _env_bool("GAS_DO_ACTIVE_LOW", True)
        self._authorized_uids = _parse_authorized_uids(os.getenv("RFID_AUTHORIZED_UIDS", ""))
        self._admin_uids = _parse_authorized_uids(os.getenv("RFID_ADMIN_UIDS", ""))
        self._rfid_cooldown_sec = max(0.2, _env_float("RFID_COOLDOWN_SEC", 2.5))
        self._rfid_auto_relock_sec = max(0.0, _env_float("RFID_AUTO_RELOCK_SEC", 0.0))

        # Simulation state
        self._sim_start = time.monotonic()
        self._sim_last_step = self._sim_start
        self._sim_temp = 23.4
        self._sim_humidity = 48.0
        self._sim_gas = 112.0
        self._sim_motion_until = 0.0
        self._sim_door_open = False

        # Arduino Serial state
        self._serial_conn: Any = None
        self._arduino_active = False
        self._serial_thread: threading.Thread | None = None
        self._serial_write_lock = threading.Lock()
        self._arduino_motion = False
        self._arduino_door_open = False

        # Direct GPIO/I2C/SPI handles (used only when Arduino Serial is not active)
        self._gpio_relays: dict[str, Any] = {}
        self._pir_device: Any = None
        self._pir_init_time = time.monotonic()
        self._pir_last_motion_time = -1e9
        self._door_device: Any = None
        self._dht_device: Any = None
        self._last_dht_read = -_DHT_MIN_INTERVAL_SEC
        self._cached_temp = 23.4
        self._cached_humidity = 48.0
        self._i2c_bus: Any = None
        self._gas_digital_device: Any = None
        self._cached_gas = 115.0
        self._rfid_reader: Any = None
        self._last_rfid_time = -self._rfid_cooldown_sec
        self._last_rfid_uid = ""
        self._rfid_access_events: deque[str] = deque(maxlen=32)
        self._stop_event = threading.Event()
        self._rfid_thread: threading.Thread | None = None
        self._relock_timer: threading.Timer | None = None

        forced_simulation = simulation_mode is True or (
            simulation_mode is None and _env_bool("SIMULATION_MODE", False)
        )
        if forced_simulation:
            self._is_pi = False
            logger.info("HardwareManager initialized in SIMULATION mode")
        elif simulation_mode is None:
            # Normal app startup keeps looking even when no USB board is attached.
            if not self._init_arduino_serial():
                logger.info("Waiting for Arduino; scanning serial ports every %.0f second", _ARDUINO_RECONNECT_SEC)
                self._start_arduino_reader()
        else:
            # Preserve the explicit direct-GPIO development/test mode.
            self._init_hardware_backend()

    @property
    def is_simulation(self) -> bool:
        """Return True when operating in software simulation mode."""
        return not self._is_pi

    def _init_hardware_backend(self) -> None:
        """Prefer Arduino Mega Serial bridge if attached; else use direct RPi4 GPIO."""
        if self._init_arduino_serial():
            return
        if self._arduino_port_override:
            # A configured bridge may be unplugged at startup. Retry it instead
            # of replacing its unavailable readings with GPIO/simulation data.
            self._start_arduino_reader()
            return
        self._init_raspberry_pi_hardware()

    def _start_arduino_reader(self) -> None:
        self._arduino_active = True
        self._serial_thread = threading.Thread(
            target=self._arduino_serial_loop,
            name="arduino-serial-reader",
            daemon=True,
        )
        self._serial_thread.start()

    def _candidate_serial_ports(self) -> list[str]:
        # A configured port is preferred, but USB enumeration may change it.
        candidates: list[str] = [self._arduino_port_override] if self._arduino_port_override else []
        try:
            import serial.tools.list_ports

            for port_info in serial.tools.list_ports.comports():
                desc = (
                    f"{getattr(port_info, 'description', '')} "
                    f"{getattr(port_info, 'manufacturer', '')} "
                    f"{getattr(port_info, 'device', '')}"
                ).lower()
                if any(
                    tok in desc
                    for tok in ("arduino", "mega", "ch340", "cp210", "usb serial", "ttyacm", "ttyusb")
                ):
                    if port_info.device not in candidates:
                        candidates.append(port_info.device)
        except Exception:
            pass

        for default_path in ("/dev/ttyACM0", "/dev/ttyACM1", "/dev/ttyUSB0", "/dev/ttyUSB1"):
            if default_path not in candidates and Path(default_path).exists():
                candidates.append(default_path)

        return candidates

    def _init_arduino_serial(self) -> bool:
        """Connect to the Arduino Mega USB Serial JSON bridge."""
        try:
            import serial
        except ImportError:
            if self._arduino_port_override:
                logger.warning("pyserial not installed; cannot open %s", self._arduino_port_override)
            return False

        ports = self._candidate_serial_ports()
        for port in ports:
            try:
                conn = serial.Serial(port, baudrate=self._arduino_baud, timeout=1.0)
                self._serial_conn = conn
                self._is_pi = True
                self._start_arduino_reader()
                logger.info(
                    "HardwareManager connected to Arduino Mega Serial bridge on %s @ %d baud",
                    port,
                    self._arduino_baud,
                )
                return True
            except Exception as exc:
                logger.debug("Could not open serial port %s: %s", port, exc)

        if self._arduino_port_override:
            logger.warning(
                "Configured ARDUINO_SERIAL_PORT=%s unavailable; retrying automatically",
                self._arduino_port_override,
            )
        return False

    def _apply_arduino_access(self, payload: dict[str, Any], *, card_scan: bool = False) -> bool:
        """Apply an RFID event or already-verified telemetry access state."""
        auth = str(payload.get("auth", "")).strip().upper()
        if auth not in {"LOCKED", "UNLOCKED", "INTRUDER_ALERT"}:
            return False
        uid = str(payload.get("rfid_uid", payload.get("rfid", "NONE"))).strip().upper()
        with self._lock:
            if card_scan and uid != "NONE":
                access = payload.get("access")
                if access == "ADMIN_GRANTED":
                    self._rfid_access_events.append("admin")
                    return True
                if access == "GRANTED":
                    self._rfid_access_events.append("door")
                elif access == "DENIED":
                    self._rfid_access_events.append("denied")
            locked = auth != "UNLOCKED"
            changed = self._devices["door_lock"] != locked
            self._devices["door_lock"] = locked
            if uid and uid != "NONE":
                if uid != self._last_rfid_uid or changed or "rfid_uid" in payload:
                    log = logger.warning if auth == "INTRUDER_ALERT" or payload.get("access") == "DENIED" else logger.info
                    log("Arduino RFID scan UID=%s auth=%s", uid, auth)
                self._last_rfid_uid = uid
                if "rfid_uid" in payload:
                    # Only real scan events, never the repeated telemetry field.
                    self._record_card_scan(uid, str(payload.get("access", "")).upper() == "GRANTED")
            if changed:
                logger.info("Arduino door lock state: %s", auth)
        return True

    def _process_arduino_line(self, raw_line: str) -> bool:
        """Parse, verify checksum, and apply one JSON line from Arduino Mega."""
        line = raw_line.strip()
        if not line.startswith("{"):
            return False

        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            return False

        if not isinstance(payload, dict):
            return False

        # RFID events are separate from checksummed sensor telemetry.
        # A partial/corrupt telemetry packet must never bypass verification.
        if (
            isinstance(payload.get("rfid_uid"), str)
            and payload["rfid_uid"].strip()
            and not any(key in payload for key in ("temp", "hum", "gas", "pir", "sig"))
        ):
            return self._apply_arduino_access(payload, card_scan=True)

        try:
            temp_f = float(payload["temp"])
            hum_f = float(payload["hum"])
            gas_i = int(payload["gas"])
            pir_i = int(payload["pir"])
        except (KeyError, TypeError, ValueError):
            return False

        if not math.isfinite(temp_f) or not math.isfinite(hum_f) or pir_i not in (0, 1):
            return False

        if self._arduino_verify_sig:
            if "sig" not in payload:
                return False
            try:
                sig = int(payload["sig"])
            except (TypeError, ValueError):
                return False
            expected_sig = (int(temp_f) + int(hum_f) + gas_i + pir_i) ^ _ARDUINO_SIG_KEY
            if sig != expected_sig:
                logger.warning(
                    "Arduino telemetry checksum mismatch (got %s, expected %s)",
                    sig,
                    expected_sig,
                )
                return False

        door_open = payload.get("door_open")

        with self._lock:
            self._cached_temp = round(
                max(-20.0, min(80.0, temp_f + self._temp_offset)), 1
            )
            self._cached_humidity = round(
                max(0.0, min(100.0, hum_f + self._humidity_offset)), 1
            )
            self._cached_gas = round(
                max(0.0, gas_i * self._arduino_gas_scale + self._arduino_gas_offset), 1
            )
            self._arduino_motion = bool(pir_i)
            self._arduino_door_open = bool(door_open)

            now = time.monotonic()
            self._last_telemetry_at = now
            if pir_i:
                self._pending_pir_motion_at = now
            physical = {"motion_detected": bool(pir_i)}
            if gas_i >= 0:
                physical["gas_level"] = self._cached_gas
            if isinstance(door_open, bool):
                physical["door_open"] = door_open
            for name, value in physical.items():
                self._real_values[name] = value
                self._real_read_at[name] = now
            # Legacy firmware sends fallback climate numbers as ordinary data.
            # Require validity and sample age so repeats cannot revive old samples.
            climate_age_ms = payload.get("climate_age_ms")
            if isinstance(climate_age_ms, (int, float)) and not isinstance(climate_age_ms, bool) and 0 <= climate_age_ms < 5000:
                for name, flag, value, valid in (
                    ("temperature", "temp_valid", self._cached_temp, -20 <= temp_f <= 80),
                    ("humidity", "hum_valid", self._cached_humidity, 0 <= hum_f <= 100),
                ):
                    if payload.get(flag) is True and valid:
                        self._real_values[name] = value
                        self._real_read_at[name] = now - climate_age_ms / 1000.0

            self._apply_arduino_access(payload)

            if isinstance(payload.get("alarm_lamp"), bool):
                self._alarm_lamp_reported = payload["alarm_lamp"]

            reported_timeout = payload.get("door_unlock_seconds")
            if type(reported_timeout) is int and 1 <= reported_timeout <= 120:
                self._door_timeout_applied = reported_timeout

            # Logical light states stay ON during the shared LED's blink pauses.
            for light in LIGHT_DEVICE_IDS:
                if isinstance(payload.get(light), bool):
                    self._devices[light] = payload[light]

            # Use the actual D7 output reported by current firmware. Gas readings
            # are inputs to backend rules, not confirmation that the relay is ON.
            if isinstance(payload.get("fan_relay"), bool):
                self._devices["fan_relay"] = payload["fan_relay"]
            elif gas_i > 450 and self._arduino_relay_device not in (*LIGHT_DEVICE_IDS, "door_lock"):
                # Compatibility with legacy firmware that omitted relay state.
                self._devices[self._arduino_relay_device] = True

        return True

    def _disconnect_arduino_serial(self, conn: Any, reason: Exception) -> None:
        """Drop only the failing connection; never replay actuator commands."""
        with self._lock:
            with self._serial_write_lock:
                if self._serial_conn is not conn:
                    return
                self._serial_conn = None
                self._last_telemetry_at = None
                self._pending_pir_motion_at = None
                self._door_timeout_applied = None
                self._door_timeout_last_sent = None
                self._alarm_lamp_reported = None
                self._alarm_lamp_last_sent = None
                try:
                    conn.close()
                except Exception:
                    pass
        if not self._stop_event.is_set():
            logger.warning("Arduino connection lost (%s); retrying every %.0f second", reason, _ARDUINO_RECONNECT_SEC)

    def _arduino_serial_loop(self) -> None:
        """Reconnect on USB errors or missing valid sensor telemetry."""
        last_valid_at = time.monotonic()
        awaiting_telemetry = True
        while not self._stop_event.is_set():
            conn = self._serial_conn
            if conn is None:
                try:
                    import serial

                    for port in self._candidate_serial_ports():
                        try:
                            conn = serial.Serial(port, baudrate=self._arduino_baud, timeout=1.0)
                        except Exception as exc:
                            logger.debug("Arduino reconnect failed on %s: %s", port, exc)
                            continue
                        if self._stop_event.is_set():
                            conn.close()
                            return
                        with self._lock:
                            self._serial_conn = conn
                            self._is_pi = True
                            self._last_telemetry_at = None
                            self._door_timeout_applied = None
                            self._door_timeout_last_sent = None
                            self._alarm_lamp_reported = None
                            self._alarm_lamp_last_sent = None
                        last_valid_at = time.monotonic()
                        awaiting_telemetry = True
                        logger.info("Arduino serial port reopened on %s; waiting for valid telemetry", port)
                        break
                except Exception as exc:
                    logger.debug("Arduino reconnect discovery failed: %s", exc)
                if self._serial_conn is None:
                    self._stop_event.wait(_ARDUINO_RECONNECT_SEC)
                    continue

            try:
                raw = conn.readline()
                if raw:
                    line = raw.decode("utf-8", errors="ignore") if isinstance(raw, (bytes, bytearray)) else str(raw)
                    self._process_arduino_line(line)
                with self._lock:
                    telemetry_at = self._last_telemetry_at
                if telemetry_at is not None and telemetry_at >= last_valid_at:
                    if awaiting_telemetry:
                        logger.info("Arduino communication confirmed: valid telemetry received")
                        awaiting_telemetry = False
                    last_valid_at = telemetry_at
                if time.monotonic() - last_valid_at >= _ARDUINO_TELEMETRY_TIMEOUT_SEC:
                    raise TimeoutError("no valid telemetry for 5 seconds")
            except Exception as exc:
                self._disconnect_arduino_serial(conn, exc)
                self._stop_event.wait(_ARDUINO_RECONNECT_SEC)

    def _send_arduino_command(self, cmd: str) -> None:
        """Send once; reconnect on failure without replaying door commands."""
        conn = self._serial_conn
        if conn is None:
            return
        try:
            with self._serial_write_lock:
                if self._serial_conn is not conn:
                    return
                conn.write(f"{cmd}\n".encode("utf-8"))
                flush = getattr(conn, "flush", None)
                if callable(flush):
                    flush()
        except Exception as exc:
            logger.warning("Failed to send command %r to Arduino: %s", cmd, exc)
            self._disconnect_arduino_serial(conn, exc)

    def _relay_coil_state(self, device_id: str, logical_state: bool) -> bool:
        """Translate logical device state into physical relay coil excitation.

        For NO/COM/NC door locks (`door_lock=True` means locked), keeping the coil
        de-energized when locked works safely for both fail-secure (COM+NO) and
        fail-safe (COM+NC) hardware when `DOOR_LOCK_INVERTED=True`.
        """
        if device_id == "door_lock" and self._door_lock_inverted:
            return not logical_state
        return logical_state

    def _init_raspberry_pi_hardware(self) -> None:
        """Initialize direct RPi4 GPIO/I2C/SPI drivers; fall back to simulation if unavailable."""
        try:
            import gpiozero

            OutputDevice = gpiozero.OutputDevice
            MotionSensor = gpiozero.MotionSensor
            Button = gpiozero.Button
            DigitalInputDevice = getattr(gpiozero, "DigitalInputDevice", Button)
        except ImportError:
            logger.warning(
                "gpiozero not installed on ARM host (and no Arduino Serial found); falling back to simulation mode"
            )
            self._is_pi = False
            return

        try:
            for dev_id in LOGICAL_DEVICE_IDS:
                # The four extra lights are wired to Mega, not Raspberry GPIO.
                if dev_id not in _GPIO_PIN_MAP:
                    continue
                pin = _GPIO_PIN_MAP[dev_id]
                coil_initial = self._relay_coil_state(dev_id, self._devices[dev_id])
                self._gpio_relays[dev_id] = OutputDevice(
                    pin,
                    active_high=self._relay_active_high,
                    initial_value=coil_initial,
                )

            try:
                self._pir_device = MotionSensor(
                    _GPIO_PIN_MAP["pir_sensor"], pull_up=False, queue_len=1
                )
            except TypeError:
                self._pir_device = MotionSensor(_GPIO_PIN_MAP["pir_sensor"])

            self._pir_init_time = time.monotonic()
            self._door_device = Button(_GPIO_PIN_MAP["door_sensor"], pull_up=True)
        except Exception as exc:
            logger.warning(
                "Failed to initialize GPIO pins (%s); falling back to simulation mode",
                exc,
            )
            self._cleanup_gpio()
            self._is_pi = False
            return

        # Optional DHT11 climate sensor
        try:
            import adafruit_dht
            import board

            pin_attr = f"D{_GPIO_PIN_MAP['dht_pin']}"
            dht_pin = getattr(board, pin_attr, None)
            if dht_pin is not None:
                try:
                    self._dht_device = adafruit_dht.DHT11(dht_pin, use_pulseio=False)
                except TypeError:
                    self._dht_device = adafruit_dht.DHT11(dht_pin)
        except Exception as exc:
            logger.info("DHT11 driver unavailable (%s); using fallback temp/humidity", exc)

        # Optional digital DO fallback for OSYOO Gas/Smoke sensor (LM393 active-LOW)
        try:
            self._gas_digital_device = DigitalInputDevice(
                _GPIO_PIN_MAP["gas_digital_pin"], pull_up=True
            )
        except Exception as exc:
            logger.info("Gas DO GPIO unavailable (%s); relying on I2C ADC if present", exc)

        # Optional I2C ADC (ADS1115 or PCF8591) for OSYOO Gas/Smoke AO pin
        try:
            import smbus2

            self._i2c_bus = smbus2.SMBus(_GPIO_PIN_MAP["gas_i2c_bus"])
            if self._gas_adc_type == "ads1115":
                # Configure AIN0 vs GND, +/-4.096V PGA, continuous conversion, 128 SPS
                self._i2c_bus.write_i2c_block_data(
                    self._gas_i2c_addr, 0x01, [0xC2, 0x83]
                )
        except Exception as exc:
            logger.info("Gas I2C ADC unavailable (%s); using DO/baseline gas reading", exc)
            if self._i2c_bus is not None:
                try:
                    self._i2c_bus.close()
                except Exception:
                    pass
                self._i2c_bus = None

        # Optional RFID RC522 reader over SPI0
        try:
            from mfrc522 import MFRC522

            try:
                self._rfid_reader = MFRC522(
                    bus=_GPIO_PIN_MAP["rfid_spi_bus"],
                    device=_GPIO_PIN_MAP["rfid_spi_dev"],
                )
            except TypeError:
                self._rfid_reader = MFRC522()

            self._rfid_thread = threading.Thread(
                target=self._rfid_poll_loop,
                name="rfid-rc522-poll",
                daemon=True,
            )
            self._rfid_thread.start()
        except Exception as exc:
            logger.info("RFID RC522 driver unavailable (%s); RFID access disabled", exc)

        logger.info("HardwareManager initialized in RASPBERRY PI GPIO mode")

    def _gas_volts_to_ppm(self, volts: float) -> float:
        """Convert analog gas sensor voltage to calibrated ppm-equivalent index."""
        v = max(0.0, volts)
        if v <= self._gas_baseline_volts:
            ratio = v / self._gas_baseline_volts
            ppm = 80.0 + ratio * 35.0
        else:
            span = self._gas_max_volts - self._gas_baseline_volts
            ratio = (v - self._gas_baseline_volts) / span
            ppm = 115.0 + ratio * (1000.0 - 115.0)
        return round(max(50.0, min(1000.0, ppm)), 1)

    def _read_gas_level(self) -> float:
        """Read OSYOO gas sensor via I2C ADC (ADS1115/PCF8591) with DO GPIO fallback."""
        adc_ppm: float | None = None
        if self._i2c_bus is not None:
            try:
                if self._gas_adc_type == "pcf8591":
                    raw_byte = int(self._i2c_bus.read_byte_data(self._gas_i2c_addr, 0x40)) & 0xFF
                    volts = (raw_byte / 255.0) * 3.3
                else:
                    data = self._i2c_bus.read_i2c_block_data(
                        self._gas_i2c_addr, 0x00, 2
                    )
                    raw = (data[0] << 8) | data[1]
                    if raw > 32767:
                        raw -= 65536
                    volts = (max(0, raw) / 32767.0) * 4.096
                adc_ppm = self._gas_volts_to_ppm(volts)
                self._real_values["gas_level"] = adc_ppm
                self._real_read_at["gas_level"] = time.monotonic()
            except Exception as exc:
                logger.debug("Gas I2C ADC read error: %s", exc)

        do_triggered = False
        if self._gas_digital_device is not None:
            try:
                pin_high = bool(self._gas_digital_device.value)
                do_triggered = (not pin_high) if self._gas_do_active_low else pin_high
            except Exception as exc:
                logger.debug("Gas DO read error: %s", exc)

        if adc_ppm is not None:
            self._cached_gas = max(adc_ppm, 450.0) if do_triggered else adc_ppm
        elif self._gas_digital_device is not None:
            self._cached_gas = 450.0 if do_triggered else 115.0

        return self._cached_gas

    def _auto_relock_door(self) -> None:
        """Relock door after timed RFID unlock."""
        try:
            self.set_device("door_lock", True)
            logger.info("RFID auto-relock engaged (door_lock=True)")
        except Exception as exc:
            logger.debug("RFID auto-relock failed: %s", exc)

    def _poll_rfid_once(self) -> str | None:
        """Perform one non-blocking RC522 scan and toggle/unlock door_lock if authorized."""
        reader = self._rfid_reader
        if reader is None:
            return None

        try:
            req_idl = getattr(reader, "PICC_REQIDL", 0x26)
            mi_ok = getattr(reader, "MI_OK", 0)
            status, _ = reader.MFRC522_Request(req_idl)
            if status != mi_ok:
                return None

            status, uid_bytes = reader.MFRC522_Anticoll()
            if status != mi_ok or not uid_bytes:
                return None
        except Exception as exc:
            logger.debug("RFID RC522 poll error: %s", exc)
            return None

        raw_uid = bytes(int(b) & 0xFF for b in uid_bytes)
        # MFRC522_Anticoll includes a checksum byte after the four UID bytes.
        uid = raw_uid[:4] if len(raw_uid) == 5 else raw_uid
        uid_hex = uid.hex().upper()
        # Keep accepting legacy GPIO configurations that include the checksum.
        uid_aliases = {
            uid_hex, str(int.from_bytes(uid, "big")),
            raw_uid.hex().upper(), str(int.from_bytes(raw_uid, "big")),
        }

        now = time.monotonic()
        with self._lock:
            if (now - self._last_rfid_time) < self._rfid_cooldown_sec:
                return None

            self._last_rfid_uid = uid_hex
            self._last_rfid_time = now

            if uid_aliases & self._admin_uids:
                self._rfid_access_events.append("admin")
                return uid_hex

            if not uid_aliases & self._authorized_uids:
                self._rfid_access_events.append("denied")
                logger.warning("Unauthorized RFID card rejected (UID=%s)", uid_hex)
                self._record_card_scan(uid_hex, False)
                return uid_hex

            self._record_card_scan(uid_hex, True)

            if self._rfid_auto_relock_sec > 0.0:
                self.set_device("door_lock", False)
                if self._relock_timer is not None:
                    self._relock_timer.cancel()
                self._relock_timer = threading.Timer(
                    self._rfid_auto_relock_sec, self._auto_relock_door
                )
                self._relock_timer.daemon = True
                self._relock_timer.start()
                logger.info(
                    "Authorized RFID card (UID=%s) unlocked door for %.1fs",
                    uid_hex,
                    self._rfid_auto_relock_sec,
                )
            else:
                new_lock_state = not self._devices["door_lock"]
                self.set_device("door_lock", new_lock_state)
                logger.info(
                    "Authorized RFID card (UID=%s) set door_lock=%s",
                    uid_hex,
                    new_lock_state,
                )
            self._rfid_access_events.append("door")
            return uid_hex

    def _rfid_poll_loop(self) -> None:
        """Background non-blocking loop polling RC522 for MIFARE tags."""
        while not self._stop_event.is_set():
            self._poll_rfid_once()
            self._stop_event.wait(_RFID_POLL_INTERVAL_SEC)

    def consume_rfid_access_events(self) -> list[str]:
        """Drain card roles reported by the reader, without exposing card UIDs."""
        with self._lock:
            events = list(self._rfid_access_events)
            self._rfid_access_events.clear()
            return events

    def _step_simulation(self) -> None:
        """Advance simulated environmental physics based on elapsed time."""
        now = time.monotonic()
        dt = max(0.0, min(5.0, now - self._sim_last_step))
        self._sim_last_step = now
        elapsed = now - self._sim_start

        # Natural ambient target + slight sinusoidal drift
        ambient_temp = 23.5 + 0.8 * math.sin(elapsed / 45.0)
        if self._devices["fan_relay"]:
            # Active fan cools the room toward 21.0°C
            target_temp = 21.0
            rate = 0.35
        else:
            target_temp = ambient_temp
            rate = 0.08

        self._sim_temp += (target_temp - self._sim_temp) * min(1.0, rate * dt)
        self._sim_temp += random.uniform(-0.04, 0.04)
        self._sim_temp = round(max(15.0, min(48.0, self._sim_temp)), 1)

        # Humidity inversely tracks temperature subtly
        target_hum = 48.5 - (self._sim_temp - 23.5) * 1.1
        self._sim_humidity += (target_hum - self._sim_humidity) * min(1.0, 0.15 * dt)
        self._sim_humidity += random.uniform(-0.15, 0.15)
        self._sim_humidity = round(max(20.0, min(90.0, self._sim_humidity)), 1)

        # Gas level decays faster when ventilation fan is running
        gas_decay_rate = 0.45 if self._devices["fan_relay"] else 0.06
        baseline_gas = 112.0 + 6.0 * math.sin(elapsed / 30.0)
        self._sim_gas += (baseline_gas - self._sim_gas) * min(1.0, gas_decay_rate * dt)
        self._sim_gas += random.uniform(-1.5, 1.5)
        self._sim_gas = round(max(50.0, min(950.0, self._sim_gas)), 1)

    def _read_pi_sensors(self) -> dict[str, float | bool]:
        """Read physical sensors (Arduino Serial bridge or direct RPi4 GPIO)."""
        if self._arduino_active:
            return {
                "temperature": self._cached_temp,
                "humidity": self._cached_humidity,
                "gas_level": self._cached_gas,
                "motion_detected": self._arduino_motion,
                "door_open": self._arduino_door_open,
            }

        now = time.monotonic()
        # DHT11 hardware allows max ~1 read every 2 seconds
        if self._dht_device is not None and (now - self._last_dht_read) >= _DHT_MIN_INTERVAL_SEC:
            self._last_dht_read = now
            try:
                t = self._dht_device.temperature
                h = self._dht_device.humidity
                if t is not None and h is not None:
                    t_f = float(t)
                    h_f = float(h)
                    if (
                        _DHT11_TEMP_MIN <= t_f <= _DHT11_TEMP_MAX
                        and _DHT11_HUM_MIN <= h_f <= _DHT11_HUM_MAX
                    ):
                        self._cached_temp = round(
                            max(0.0, min(50.0, t_f + self._temp_offset)), 1
                        )
                        self._cached_humidity = round(
                            max(20.0, min(90.0, h_f + self._humidity_offset)), 1
                        )
                        for name, value in (("temperature", self._cached_temp), ("humidity", self._cached_humidity)):
                            self._real_values[name] = value
                            self._real_read_at[name] = now
            except RuntimeError:
                pass  # Normal transient checksum miss on DHT11 sensors
            except Exception as exc:
                logger.debug("DHT11 read error: %s", exc)

        gas_val = self._read_gas_level()

        if (now - self._pir_init_time) < self._pir_warmup_sec:
            motion = False
        else:
            raw_motion = (
                bool(self._pir_device.motion_detected) if self._pir_device else False
            )
            if raw_motion:
                self._pir_last_motion_time = now
                motion = True
            elif (
                self._pir_hold_sec > 0.0
                and (now - self._pir_last_motion_time) < self._pir_hold_sec
            ):
                motion = True
            else:
                motion = False

        # Normally-closed magnetic reed switch: pressed = closed, released = open
        door_open = not bool(self._door_device.is_pressed) if self._door_device else False

        if self._pir_device is not None and (now - self._pir_init_time) >= self._pir_warmup_sec:
            self._real_values["motion_detected"] = motion
            self._real_read_at["motion_detected"] = now
            if motion:
                self._pending_pir_motion_at = now
        if self._door_device is not None:
            self._real_values["door_open"] = door_open
            self._real_read_at["door_open"] = now

        return {
            "temperature": self._cached_temp,
            "humidity": self._cached_humidity,
            "gas_level": gas_val,
            "motion_detected": motion,
            "door_open": door_open,
        }

    def read_sensors(self) -> dict[str, float | bool]:
        """Return current sensor readings in a thread-safe dictionary."""
        with self._lock:
            if self._is_pi:
                return self._read_pi_sensors()

            self._step_simulation()
            motion = time.monotonic() < self._sim_motion_until
            return {
                "temperature": self._sim_temp,
                "humidity": self._sim_humidity,
                "gas_level": self._sim_gas,
                "motion_detected": motion,
                "door_open": self._sim_door_open,
            }

    def get_real_sensor_state(self) -> tuple[dict[str, float | bool | None], dict[str, Any]]:
        """Physical readings only; retain for 5s, report Arduino silence at 2s.

        RFID events and invalid packets never refresh telemetry freshness.
        Digital gas threshold inputs cannot supply a numeric gas measurement.
        """
        with self._lock:
            self.read_sensors()
            now = time.monotonic()
            names = ("temperature", "humidity", "gas_level", "motion_detected", "door_open")
            ages = {name: max(0.0, now - self._real_read_at[name]) if name in self._real_read_at else None for name in names}
            values = {name: self._real_values.get(name) if ages[name] is not None and ages[name] < 5.0 else None for name in names}
            age = max(0.0, now - self._last_telemetry_at) if self._last_telemetry_at is not None else None
            source = "arduino" if self._arduino_active or self._arduino_port_override else ("gpio" if self._is_pi else "unavailable")
            return values, {
                "source": source,
                "connected": source == "arduino" and age is not None and age < 2.0,
                "telemetry_age_seconds": age,
                "sensor_age_seconds": ages,
            }

    @property
    def door_unlock_seconds_applied(self) -> int | None:
        with self._lock:
            return self._door_timeout_applied

    def consume_pir_motion(self) -> bool:
        """Consume a recent physical PIR event once, even if its level fell.

        The reader may receive both HIGH and LOW before the 1 Hz rules loop.
        UI snapshots still report the actual current level, not this event latch.
        """
        with self._lock:
            detected_at = self._pending_pir_motion_at
            self._pending_pir_motion_at = None
            return detected_at is not None and time.monotonic() - detected_at < 2.0

    def configure_door_timeout(self, seconds: int) -> None:
        """Synchronize persisted timeout; retry until telemetry confirms it."""
        if type(seconds) is not int or not 1 <= seconds <= 120:
            raise ValueError("Door unlock timeout must be 1..120 seconds")
        with self._lock:
            if self._is_pi and not self._arduino_active:
                self._rfid_auto_relock_sec = float(seconds)
                self._door_timeout_applied = seconds
                return
            if self._serial_conn is None or self._door_timeout_applied == seconds:
                return
            now = time.monotonic()
            if self._door_timeout_last_sent is not None:
                last_value, last_at = self._door_timeout_last_sent
                if last_value == seconds and now - last_at < 2.0:
                    return
            self._send_arduino_command(f"DOOR_TIMEOUT={seconds}")
            self._door_timeout_last_sent = (seconds, now)

    def _record_card_scan(self, uid: str, granted: bool) -> None:
        with self._lock:
            self._card_scans.append({"uid": uid, "granted": bool(granted), "at": time.monotonic()})

    def consume_card_scans(self) -> list[dict[str, Any]]:
        """Return and clear RFID scans seen since the last call (oldest first)."""
        with self._lock:
            scans = list(self._card_scans)
            self._card_scans.clear()
            return scans

    @property
    def alarm_lamp_active(self) -> bool:
        with self._lock:
            return self._alarm_lamp_desired

    def set_alarm_lamp(self, active: bool) -> None:
        """Blink the alarm lamp while an alarm is active; idempotent, safe at 1 Hz.

        The command is resent until Arduino telemetry confirms it, so a board
        reset or reconnect during an alarm restarts the blinking.
        """
        active = bool(active)
        with self._lock:
            if active != self._alarm_lamp_desired:
                logger.info("Alarm lamp %s", "blinking" if active else "off")
            self._alarm_lamp_desired = active
            believed = self._alarm_lamp_reported
            if believed is None:
                # No confirmation yet (just connected, or old firmware): assume
                # the last command took effect; a fresh board starts with it off.
                last = self._alarm_lamp_last_sent
                believed = last[0] if last is not None else False
                if believed == active:
                    return
            if self._serial_conn is None or believed == active:
                return
            now = time.monotonic()
            if self._alarm_lamp_last_sent is not None:
                last_value, last_at = self._alarm_lamp_last_sent
                if last_value == active and now - last_at < 1.0:
                    return
            self._send_arduino_command("ALARM_LAMP_ON" if active else "ALARM_LAMP_OFF")
            self._alarm_lamp_last_sent = (active, now)

    def get_devices(self) -> dict[str, bool]:
        """Return a copy of all logical actuator states."""
        with self._lock:
            return dict(self._devices)

    def set_device(self, device_id: str, state: bool) -> dict[str, bool]:
        """Set a logical actuator state and drive Arduino Serial or RPi GPIO."""
        if device_id not in LOGICAL_DEVICE_IDS:
            raise ValueError(f"Unknown logical device_id: {device_id}")

        with self._lock:
            target_state = bool(state)
            self._devices[device_id] = target_state

            if self._is_pi and self._serial_conn is not None:
                if device_id == "door_lock":
                    self._send_arduino_command("LOCK" if target_state else "UNLOCK")
                elif device_id in LIGHT_DEVICE_IDS:
                    suffix = "ON" if target_state else "OFF"
                    self._send_arduino_command(f"{device_id.upper()}_{suffix}")
                elif device_id == "fan_relay":
                    self._send_arduino_command("RELAY_ON" if target_state else "RELAY_OFF")
            elif self._is_pi and device_id in self._gpio_relays:
                relay = self._gpio_relays[device_id]
                if self._relay_coil_state(device_id, target_state):
                    relay.on()
                else:
                    relay.off()
            return dict(self._devices)

    def trigger_simulation(
        self, event: str, value: float | bool | None = None
    ) -> dict[str, float | bool]:
        """Inject simulated sensor anomalies for hackathon demos and tests."""
        with self._lock:
            if event == "motion":
                duration = float(value) if isinstance(value, (int, float)) else 6.0
                self._sim_motion_until = time.monotonic() + max(1.0, duration)
            elif event == "door":
                self._sim_door_open = (
                    bool(value) if value is not None else not self._sim_door_open
                )
            elif event == "temp_spike":
                self._sim_temp = float(value) if value is not None else 31.5
            elif event == "gas_spike":
                self._sim_gas = float(value) if value is not None else 420.0
            elif event == "card":
                # value False simulates an unknown card; anything else a valid one.
                granted = value is None or bool(value)
                self._record_card_scan("SIMULATED" if granted else "UNKNOWN", granted)
            elif event == "reset":
                self._sim_temp = 23.4
                self._sim_humidity = 48.0
                self._sim_gas = 112.0
                self._sim_motion_until = 0.0
                self._sim_door_open = False
            else:
                raise ValueError(f"Unsupported simulation event: {event}")
            return self.read_sensors()

    def _cleanup_gpio(self) -> None:
        self._stop_event.set()
        if self._relock_timer is not None:
            self._relock_timer.cancel()
            self._relock_timer = None
        self._rfid_thread = None
        self._serial_thread = None

        if self._serial_conn is not None:
            try:
                self._serial_conn.close()
            except Exception:
                pass
            self._serial_conn = None

        for dev in self._gpio_relays.values():
            try:
                dev.close()
            except Exception:
                pass
        self._gpio_relays.clear()

        for dev in (self._pir_device, self._door_device, self._gas_digital_device):
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass
        self._pir_device = None
        self._door_device = None
        self._gas_digital_device = None

        if self._dht_device is not None:
            for method_name in ("exit", "close"):
                fn = getattr(self._dht_device, method_name, None)
                if callable(fn):
                    try:
                        fn()
                        break
                    except Exception:
                        pass
            self._dht_device = None

        if self._i2c_bus is not None:
            try:
                self._i2c_bus.close()
            except Exception:
                pass
            self._i2c_bus = None

        if self._rfid_reader is not None:
            for method_name in ("close", "cleanup"):
                fn = getattr(self._rfid_reader, method_name, None)
                if callable(fn):
                    try:
                        fn()
                        break
                    except Exception:
                        pass
            self._rfid_reader = None

    def close(self) -> None:
        """Release underlying hardware resources."""
        self._stop_event.set()
        for thread in (self._serial_thread, self._rfid_thread):
            if thread is not None and thread.is_alive():
                thread.join(timeout=1.0)
        with self._lock:
            # The discovery worker can own a port before physical mode starts.
            self._cleanup_gpio()

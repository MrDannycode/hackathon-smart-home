"""Hardware abstraction for sensors and relay actuators.

Automatically detects Raspberry Pi Linux ARM environments and uses
`gpiozero` / `adafruit_dht` / `smbus2` when available, falling back seamlessly
to a physics-aware simulator on development laptops.

Raw GPIO pin mappings are strictly private to this module.
"""

from __future__ import annotations

import logging
import math
import os
import platform
import random
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

LOGICAL_DEVICE_IDS = (
    "living_light",
    "hallway_light",
    "fan_relay",
    "door_lock",
)

# Private GPIO/I2C mapping for Raspberry Pi 4 (BCM numbering).
# Never expose these raw numbers outside hardware/.
_GPIO_PIN_MAP: dict[str, int] = {
    "living_light": 17,
    "hallway_light": 27,
    "fan_relay": 22,
    "door_lock": 23,
    "pir_sensor": 24,
    "door_sensor": 25,
    "dht_pin": 4,
    "gas_i2c_bus": 1,
    "gas_i2c_addr": 0x48,  # ADS1115 default I2C address
}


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
        if simulation_mode is None:
            self._is_pi = detect_raspberry_pi()
        else:
            self._is_pi = not simulation_mode

        self._devices: dict[str, bool] = {
            "living_light": False,
            "hallway_light": False,
            "fan_relay": False,
            "door_lock": True,
        }

        # Simulation state
        self._sim_start = time.monotonic()
        self._sim_last_step = self._sim_start
        self._sim_temp = 23.4
        self._sim_humidity = 48.0
        self._sim_gas = 112.0
        self._sim_motion_until = 0.0
        self._sim_door_open = False

        # Real GPIO handles (populated only when on Pi with libraries installed)
        self._gpio_relays: dict[str, Any] = {}
        self._pir_device: Any = None
        self._door_device: Any = None
        self._dht_device: Any = None
        self._i2c_bus: Any = None
        self._last_dht_read = 0.0
        self._cached_temp = 23.4
        self._cached_humidity = 48.0

        if self._is_pi:
            self._init_raspberry_pi_hardware()
        else:
            logger.info("HardwareManager initialized in SIMULATION mode")

    @property
    def is_simulation(self) -> bool:
        """Return True when operating in software simulation mode."""
        return not self._is_pi

    def _init_raspberry_pi_hardware(self) -> None:
        """Initialize GPIO/I2C drivers; fall back to simulation if unavailable."""
        try:
            from gpiozero import Button, MotionSensor, OutputDevice
        except ImportError:
            logger.warning(
                "gpiozero not installed on ARM host; falling back to simulation mode"
            )
            self._is_pi = False
            return

        try:
            for dev_id in LOGICAL_DEVICE_IDS:
                pin = _GPIO_PIN_MAP[dev_id]
                initial = self._devices[dev_id]
                # Standard relay modules are often active-high or configurable;
                # active_high=True is clean default for MOSFET/solid-state relays.
                self._gpio_relays[dev_id] = OutputDevice(
                    pin, active_high=True, initial_value=initial
                )

            self._pir_device = MotionSensor(_GPIO_PIN_MAP["pir_sensor"])
            self._door_device = Button(_GPIO_PIN_MAP["door_sensor"], pull_up=True)
        except Exception as exc:
            logger.warning(
                "Failed to initialize GPIO pins (%s); falling back to simulation mode",
                exc,
            )
            self._cleanup_gpio()
            self._is_pi = False
            return

        # Optional DHT22 climate sensor
        try:
            import adafruit_dht
            import board

            pin_attr = f"D{_GPIO_PIN_MAP['dht_pin']}"
            dht_pin = getattr(board, pin_attr, None)
            if dht_pin is not None:
                self._dht_device = adafruit_dht.DHT22(dht_pin, use_pulseio=False)
        except Exception as exc:
            logger.info("DHT22 driver unavailable (%s); using fallback temp/humidity", exc)

        # Optional I2C ADS1115 ADC for analog gas sensor (MQ-2 / MQ-135)
        try:
            import smbus2

            self._i2c_bus = smbus2.SMBus(_GPIO_PIN_MAP["gas_i2c_bus"])
        except Exception as exc:
            logger.info("I2C bus unavailable (%s); using baseline gas reading", exc)

        logger.info("HardwareManager initialized in RASPBERRY PI mode")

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
        """Read physical Raspberry Pi sensors with safe error guards."""
        now = time.monotonic()
        # DHT22 hardware allows max ~1 read every 2 seconds
        if self._dht_device is not None and (now - self._last_dht_read) >= 2.0:
            self._last_dht_read = now
            try:
                t = self._dht_device.temperature
                h = self._dht_device.humidity
                if t is not None and h is not None:
                    self._cached_temp = round(float(t), 1)
                    self._cached_humidity = round(float(h), 1)
            except RuntimeError:
                pass  # Normal transient checksum miss on DHT sensors
            except Exception as exc:
                logger.debug("DHT read error: %s", exc)

        gas_val = 115.0
        if self._i2c_bus is not None:
            try:
                # Read ADS1115 conversion register (if configured in continuous mode)
                data = self._i2c_bus.read_i2c_block_data(
                    _GPIO_PIN_MAP["gas_i2c_addr"], 0x00, 2
                )
                raw = (data[0] << 8) | data[1]
                if raw > 32767:
                    raw -= 65536
                gas_val = round(max(50.0, min(1000.0, (abs(raw) / 32767.0) * 800.0)), 1)
            except Exception:
                pass

        motion = bool(self._pir_device.motion_detected) if self._pir_device else False
        # Normally-closed magnetic reed switch: pressed = closed, released = open
        door_open = not bool(self._door_device.is_pressed) if self._door_device else False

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

    def get_devices(self) -> dict[str, bool]:
        """Return a copy of all logical actuator states."""
        with self._lock:
            return dict(self._devices)

    def set_device(self, device_id: str, state: bool) -> dict[str, bool]:
        """Set a logical actuator state and drive GPIO if in Raspberry Pi mode."""
        if device_id not in LOGICAL_DEVICE_IDS:
            raise ValueError(f"Unknown logical device_id: {device_id}")

        with self._lock:
            target_state = bool(state)
            self._devices[device_id] = target_state
            if self._is_pi and device_id in self._gpio_relays:
                relay = self._gpio_relays[device_id]
                if target_state:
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
        for dev in self._gpio_relays.values():
            try:
                dev.close()
            except Exception:
                pass
        self._gpio_relays.clear()
        for dev in (self._pir_device, self._door_device, self._dht_device):
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass
        if self._i2c_bus is not None:
            try:
                self._i2c_bus.close()
            except Exception:
                pass

    def close(self) -> None:
        """Release underlying hardware resources."""
        with self._lock:
            if self._is_pi:
                self._cleanup_gpio()

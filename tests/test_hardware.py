"""Unit tests for hardware abstraction, Raspberry Pi 4 drivers, and camera simulation."""

from __future__ import annotations

import json
import sys
import time
import types
from pathlib import Path

import pytest

from hardware.camera import CameraManager
from hardware.sensors import HardwareManager, LOGICAL_DEVICE_IDS


class _FakeOutputDevice:
    def __init__(self, pin: int, active_high: bool = True, initial_value: bool = False) -> None:
        self.pin = pin
        self.active_high = active_high
        self.value = bool(initial_value)
        self.closed = False

    def on(self) -> None:
        self.value = True

    def off(self) -> None:
        self.value = False

    def close(self) -> None:
        self.closed = True


class _FakeMotionSensor:
    def __init__(self, pin: int, pull_up: bool = False, queue_len: int = 1) -> None:
        self.pin = pin
        self.pull_up = pull_up
        self.queue_len = queue_len
        self.motion_detected = False
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeButton:
    def __init__(self, pin: int, pull_up: bool = True) -> None:
        self.pin = pin
        self.pull_up = pull_up
        self.is_pressed = True
        self.value = 1
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeDigitalInputDevice:
    def __init__(self, pin: int, pull_up: bool = True) -> None:
        self.pin = pin
        self.pull_up = pull_up
        self.value = 1  # HIGH by default (idle for active-LOW OSYOO gas DO)
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeDHT11:
    def __init__(self, pin: object, use_pulseio: bool = False) -> None:
        self.pin = pin
        self.use_pulseio = use_pulseio
        self.temperature: float | None = 24.0
        self.humidity: float | None = 52.0
        self.raise_runtime = False
        self.exited = False

    def __getattribute__(self, name: str) -> object:
        if name in {"temperature", "humidity"} and object.__getattribute__(self, "raise_runtime"):
            raise RuntimeError("Checksum did not validate. Try again.")
        return object.__getattribute__(self, name)

    def exit(self) -> None:
        self.exited = True


class _FakeSMBus:
    def __init__(self, bus_num: int) -> None:
        self.bus_num = bus_num
        self.written_configs: list[tuple[int, int, list[int]]] = []
        # Default ADS1115 raw conversion: ~0.6V at +/-4.096V FSR -> ~4800 -> [0x12, 0xC0]
        self.ads_bytes: list[int] = [0x12, 0xC0]
        self.pcf_byte: int = 46  # ~0.6V on 3.3V 8-bit ADC
        self.closed = False

    def write_i2c_block_data(self, addr: int, reg: int, data: list[int]) -> None:
        self.written_configs.append((addr, reg, list(data)))

    def read_i2c_block_data(self, addr: int, reg: int, length: int) -> list[int]:
        return list(self.ads_bytes[:length])

    def read_byte_data(self, addr: int, reg: int) -> int:
        return self.pcf_byte

    def close(self) -> None:
        self.closed = True


class _FakeMFRC522:
    PICC_REQIDL = 0x26
    MI_OK = 0
    MI_ERR = 2

    def __init__(self, bus: int = 0, device: int = 0) -> None:
        self.bus = bus
        self.device = device
        self.next_uid: list[int] | None = None
        self.closed = False

    def MFRC522_Request(self, req_mode: int) -> tuple[int, int]:
        if self.next_uid is not None:
            return (self.MI_OK, 0x04)
        return (self.MI_ERR, 0)

    def MFRC522_Anticoll(self) -> tuple[int, list[int]]:
        if self.next_uid is not None:
            return (self.MI_OK, list(self.next_uid))
        return (self.MI_ERR, [])

    def close(self) -> None:
        self.closed = True


class _FakeSerial:
    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 1.0) -> None:
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.lines: list[bytes] = []
        self.written: list[bytes] = []
        self.closed = False

    def readline(self) -> bytes:
        if self.lines:
            return self.lines.pop(0)
        time.sleep(0.02)
        return b""

    def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def _install_fake_serial_module(
    monkeypatch: pytest.MonkeyPatch, port: str = "/dev/ttyACM0"
) -> dict[str, object]:
    created: dict[str, object] = {}

    serial_mod = types.ModuleType("serial")
    tools_mod = types.ModuleType("serial.tools")
    list_ports_mod = types.ModuleType("serial.tools.list_ports")

    def _serial_factory(p: str, baudrate: int = 115200, timeout: float = 1.0) -> _FakeSerial:
        inst = _FakeSerial(p, baudrate=baudrate, timeout=timeout)
        created["serial"] = inst
        return inst

    def _comports() -> list[object]:
        port_info = types.SimpleNamespace(
            device=port,
            description="Arduino Mega 2560",
            manufacturer="Arduino LLC",
        )
        return [port_info]

    serial_mod.Serial = _serial_factory  # type: ignore[attr-defined]
    list_ports_mod.comports = _comports  # type: ignore[attr-defined]
    tools_mod.list_ports = list_ports_mod  # type: ignore[attr-defined]
    serial_mod.tools = tools_mod  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "serial", serial_mod)
    monkeypatch.setitem(sys.modules, "serial.tools", tools_mod)
    monkeypatch.setitem(sys.modules, "serial.tools.list_ports", list_ports_mod)
    return created


def _install_fake_pi_modules(monkeypatch: pytest.MonkeyPatch, *, include_smbus: bool = True) -> dict[str, object]:
    created: dict[str, object] = {}

    gpiozero_mod = types.ModuleType("gpiozero")
    gpiozero_mod.OutputDevice = _FakeOutputDevice  # type: ignore[attr-defined]
    gpiozero_mod.MotionSensor = _FakeMotionSensor  # type: ignore[attr-defined]
    gpiozero_mod.Button = _FakeButton  # type: ignore[attr-defined]
    gpiozero_mod.DigitalInputDevice = _FakeDigitalInputDevice  # type: ignore[attr-defined]

    board_mod = types.ModuleType("board")
    board_mod.D4 = "BOARD_D4"  # type: ignore[attr-defined]

    dht_mod = types.ModuleType("adafruit_dht")

    def _dht11_factory(pin: object, use_pulseio: bool = False) -> _FakeDHT11:
        inst = _FakeDHT11(pin, use_pulseio=use_pulseio)
        created["dht"] = inst
        return inst

    dht_mod.DHT11 = _dht11_factory  # type: ignore[attr-defined]

    mfrc_mod = types.ModuleType("mfrc522")

    def _mfrc_factory(bus: int = 0, device: int = 0) -> _FakeMFRC522:
        inst = _FakeMFRC522(bus=bus, device=device)
        created["rfid"] = inst
        return inst

    mfrc_mod.MFRC522 = _mfrc_factory  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "gpiozero", gpiozero_mod)
    monkeypatch.setitem(sys.modules, "board", board_mod)
    monkeypatch.setitem(sys.modules, "adafruit_dht", dht_mod)
    monkeypatch.setitem(sys.modules, "mfrc522", mfrc_mod)

    if include_smbus:
        smbus_mod = types.ModuleType("smbus2")

        def _smbus_factory(bus_num: int) -> _FakeSMBus:
            inst = _FakeSMBus(bus_num)
            created["smbus"] = inst
            return inst

        smbus_mod.SMBus = _smbus_factory  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "smbus2", smbus_mod)
    else:
        monkeypatch.delitem(sys.modules, "smbus2", raising=False)

    return created


def test_hardware_manager_simulation_sensors_and_devices() -> None:
    hw = HardwareManager(simulation_mode=True)
    try:
        assert hw.is_simulation is True
        sensors = hw.read_sensors()
        assert set(sensors.keys()) == {
            "temperature",
            "humidity",
            "gas_level",
            "motion_detected",
            "door_open",
        }
        devices = hw.get_devices()
        assert tuple(devices.keys()) == LOGICAL_DEVICE_IDS
        assert devices["door_lock"] is True

        updated = hw.set_device("living_light", True)
        assert updated["living_light"] is True

        with pytest.raises(ValueError):
            hw.set_device("gpio_17", True)

        hw.trigger_simulation("temp_spike", 32.0)
        assert hw.read_sensors()["temperature"] >= 30.0

        hw.trigger_simulation("motion", 3.0)
        assert hw.read_sensors()["motion_detected"] is True

        hw.trigger_simulation("reset")
        assert hw.read_sensors()["motion_detected"] is False
    finally:
        hw.close()


def test_rpi_relays_dht11_pir_and_ads1115_calibration(monkeypatch: pytest.MonkeyPatch) -> None:
    created = _install_fake_pi_modules(monkeypatch, include_smbus=True)
    monkeypatch.setenv("DHT_TEMP_OFFSET", "1.5")
    monkeypatch.setenv("DHT_HUMIDITY_OFFSET", "-2.0")

    hw = HardwareManager(simulation_mode=False)
    try:
        assert hw.is_simulation is False

        # Verify NO/COM/NC relay calibration: active-LOW default, door_lock de-energized when locked
        living_relay = hw._gpio_relays["living_light"]
        lock_relay = hw._gpio_relays["door_lock"]
        assert living_relay.active_high is False
        assert living_relay.value is False
        assert lock_relay.active_high is False
        assert lock_relay.value is False

        hw.set_device("living_light", True)
        assert living_relay.value is True
        hw.set_device("door_lock", False)  # unlock energizes relay coil
        assert lock_relay.value is True
        hw.set_device("door_lock", True)  # lock de-energizes relay coil
        assert lock_relay.value is False

        # Verify ADS1115 received AIN0 continuous-conversion config
        smbus: _FakeSMBus = created["smbus"]  # type: ignore[assignment]
        assert smbus.written_configs == [(0x48, 0x01, [0xC2, 0x83])]

        # Verify DHT11 read with calibration offsets + clean air gas + PIR + door
        readings = hw.read_sensors()
        assert set(readings.keys()) == {
            "temperature",
            "humidity",
            "gas_level",
            "motion_detected",
            "door_open",
        }
        assert readings["temperature"] == 25.5
        assert readings["humidity"] == 50.0
        assert 90.0 <= float(readings["gas_level"]) <= 130.0
        assert readings["motion_detected"] is False
        assert readings["door_open"] is False

        # Trigger OSYOO PIR, open door reed, and spike gas voltage (~2.0V -> raw 16000)
        hw._pir_device.motion_detected = True
        hw._door_device.is_pressed = False
        smbus.ads_bytes = [0x3E, 0x80]
        # Force DHT11 runtime checksum error & verify cached temp/humidity stay intact
        dht: _FakeDHT11 = created["dht"]  # type: ignore[assignment]
        dht.raise_runtime = True
        hw._last_dht_read = -10.0

        readings_alert = hw.read_sensors()
        assert readings_alert["temperature"] == 25.5
        assert readings_alert["humidity"] == 50.0
        assert float(readings_alert["gas_level"]) > 300.0
        assert readings_alert["motion_detected"] is True
        assert readings_alert["door_open"] is True
    finally:
        hw.close()

    dht_inst: _FakeDHT11 = created["dht"]  # type: ignore[assignment]
    assert dht_inst.exited is True


def test_rpi_gas_pcf8591_and_digital_do_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Digital DO fallback when smbus2 is unavailable
    _install_fake_pi_modules(monkeypatch, include_smbus=False)
    hw_do = HardwareManager(simulation_mode=False)
    try:
        assert hw_do.read_sensors()["gas_level"] == 115.0
        # OSYOO LM393 DO pulls LOW when smoke/gas exceeds potentiometer threshold
        hw_do._gas_digital_device.value = 0
        assert hw_do.read_sensors()["gas_level"] == 450.0
    finally:
        hw_do.close()

    # 2. PCF8591 I2C ADC calibration
    created = _install_fake_pi_modules(monkeypatch, include_smbus=True)
    monkeypatch.setenv("GAS_ADC_TYPE", "pcf8591")
    hw_pcf = HardwareManager(simulation_mode=False)
    try:
        smbus: _FakeSMBus = created["smbus"]  # type: ignore[assignment]
        assert smbus.written_configs == []
        assert 90.0 <= float(hw_pcf.read_sensors()["gas_level"]) <= 130.0
        smbus.pcf_byte = 180  # ~2.33V -> high gas reading
        assert float(hw_pcf.read_sensors()["gas_level"]) > 500.0
    finally:
        hw_pcf.close()


def test_rpi_dht11_rejects_out_of_range_and_pir_warmup(monkeypatch: pytest.MonkeyPatch) -> None:
    created = _install_fake_pi_modules(monkeypatch, include_smbus=True)
    monkeypatch.setenv("PIR_WARMUP_SEC", "60.0")
    hw = HardwareManager(simulation_mode=False)
    try:
        dht: _FakeDHT11 = created["dht"]  # type: ignore[assignment]
        dht.temperature = 85.0  # Invalid for DHT11 (0-50C)
        dht.humidity = 5.0      # Invalid for DHT11 (20-90%)
        hw._pir_device.motion_detected = True

        readings = hw.read_sensors()
        assert readings["temperature"] == 23.4
        assert readings["humidity"] == 48.0
        assert readings["motion_detected"] is False
    finally:
        hw.close()


def test_rpi_rfid_rc522_authorization_cooldown_and_relock(monkeypatch: pytest.MonkeyPatch) -> None:
    created = _install_fake_pi_modules(monkeypatch, include_smbus=True)
    monkeypatch.setenv("RFID_AUTHORIZED_UIDS", "A1B2C3D4,01020304")
    monkeypatch.setenv("RFID_ADMIN_UIDS", "01020304")
    monkeypatch.setenv("RFID_COOLDOWN_SEC", "0.25")
    monkeypatch.setenv("RFID_AUTO_RELOCK_SEC", "0.15")

    hw = HardwareManager(simulation_mode=False)
    try:
        assert hw._rfid_thread is not None and hw._rfid_thread.is_alive()
        # Pause background polling so _poll_rfid_once() assertions are deterministic
        hw._stop_event.set()
        hw._rfid_thread.join(timeout=1.0)

        rfid: _FakeMFRC522 = created["rfid"]  # type: ignore[assignment]
        assert hw.get_devices()["door_lock"] is True

        # Unauthorized card is ignored
        rfid.next_uid = [0xDE, 0xAD, 0xBE, 0xEF]
        assert hw._poll_rfid_once() == "DEADBEEF"
        assert hw.get_devices()["door_lock"] is True

        time.sleep(0.3)
        rfid.next_uid = [0x01, 0x02, 0x03, 0x04, 0x04]
        assert hw._poll_rfid_once() == "01020304"
        assert hw.get_devices()["door_lock"] is True

        # Wait past cooldown, then tap authorized card -> unlocks and auto-relocks
        time.sleep(0.3)
        rfid.next_uid = [0xA1, 0xB2, 0xC3, 0xD4]
        assert hw._poll_rfid_once() == "A1B2C3D4"
        assert hw.get_devices()["door_lock"] is False

        # Immediate re-scan inside cooldown is debounced
        assert hw._poll_rfid_once() is None

        # Wait for auto-relock timer
        time.sleep(0.25)
        assert hw.get_devices()["door_lock"] is True
        assert hw.consume_rfid_access_events() == ["denied", "admin", "door"]
        assert hw.consume_rfid_access_events() == []
    finally:
        hw.close()
        assert hw._rfid_thread is None


def test_rpi_falls_back_to_simulation_when_gpiozero_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "gpiozero", raising=False)
    real_import = __import__

    def _block_gpiozero(name: str, *args: object, **kwargs: object) -> object:
        if name == "gpiozero":
            raise ImportError("No module named 'gpiozero'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", _block_gpiozero)
    hw = HardwareManager(simulation_mode=False)
    try:
        assert hw.is_simulation is True
        assert set(hw.read_sensors().keys()) == {
            "temperature",
            "humidity",
            "gas_level",
            "motion_detected",
            "door_open",
        }
    finally:
        hw.close()


def test_arduino_mega_serial_bridge_checksum_commands_and_rfid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = _install_fake_serial_module(monkeypatch, port="/dev/ttyACM0")
    monkeypatch.setenv("ARDUINO_SERIAL_PORT", "/dev/ttyACM0")

    hw = HardwareManager()
    try:
        assert hw.is_simulation is False
        assert hw._serial_thread is not None
        # Pause background serial thread for deterministic frame testing
        hw._stop_event.set()
        hw._serial_thread.join(timeout=1.0)

        ser: _FakeSerial = created["serial"]  # type: ignore[assignment]
        assert ser.port == "/dev/ttyACM0"
        assert ser.baudrate == 115200

        # Valid telemetry frame with sig = (24 + 51 + 140 + 1) ^ 0x5A
        sig_ok = (24 + 51 + 140 + 1) ^ 0x5A
        frame_ok = json.dumps(
            {
                "temp": 24.5,
                "hum": 51.0,
                "gas": 140,
                "pir": 1,
                "rfid": "A1B2C3D4",
                "auth": "UNLOCKED",
                "sig": sig_ok,
            }
        )
        assert hw._process_arduino_line(frame_ok) is True
        sensors = hw.read_sensors()
        assert sensors == {
            "temperature": 24.5,
            "humidity": 51.0,
            "gas_level": 140.0,
            "motion_detected": True,
            "door_open": False,
        }
        assert hw.get_devices()["door_lock"] is False

        # Tampered/corrupted checksum frame must be dropped
        frame_bad = json.dumps(
            {
                "temp": 49.0,
                "hum": 10.0,
                "gas": 999,
                "pir": 0,
                "rfid": "NONE",
                "auth": "LOCKED",
                "sig": 0,
            }
        )
        assert hw._process_arduino_line(frame_bad) is False
        assert hw.read_sensors()["temperature"] == 24.5

        # Critical gas > 450 mirrors local Arduino fail-safe relay activation
        sig_gas = (25 + 50 + 520 + 0) ^ 0x5A
        frame_gas = json.dumps(
            {
                "temp": 25.0,
                "hum": 50.0,
                "gas": 520,
                "pir": 0,
                "rfid": "DEADBEEF",
                "auth": "INTRUDER_ALERT",
                "sig": sig_gas,
            }
        )
        assert hw._process_arduino_line(frame_gas) is True
        assert hw.read_sensors()["gas_level"] == 520.0
        assert hw.get_devices()["fan_relay"] is True
        assert hw.get_devices()["door_lock"] is True

        # Outgoing commands to Arduino Mega
        hw.set_device("fan_relay", True)
        hw.set_device("fan_relay", False)
        hw.set_device("door_lock", True)
        assert ser.written == [b"RELAY_ON\n", b"RELAY_OFF\n", b"LOCK\n"]
    finally:
        hw.close()
        assert ser.closed is True


def test_camera_manager_synthetic_and_snapshot(tmp_path: Path) -> None:
    cam = CameraManager(snapshot_dir=tmp_path, prefer_synthetic=True)
    cam.start()
    try:
        assert cam.backend_name == "synthetic"
        frame = cam.get_jpeg_frame()
        # JPEG magic bytes
        assert frame.startswith(b"\xff\xd8")

        cam.set_simulated_motion(3.0)
        assert cam.check_motion() is True

        snap = cam.capture_snapshot("test")
        assert snap is not None
        assert snap.startswith("test_") and snap.endswith(".jpg")
        assert (tmp_path / snap).is_file()
    finally:
        cam.stop()

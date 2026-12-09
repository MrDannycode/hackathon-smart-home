"""Physical telemetry availability, grace periods and REST/WS presentation."""

import json
import queue
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import hardware.sensors as sensors_module
from backend.config import Settings
from backend.main import create_app
from hardware.sensors import HardwareManager


@pytest.fixture
def physical(monkeypatch):
    class Serial:
        def readline(self):
            try:
                return queue.Queue().get(timeout=0.01)
            except queue.Empty:
                return b""

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "serial", SimpleNamespace(Serial=lambda *a, **k: Serial()))
    monkeypatch.setenv("ARDUINO_SERIAL_PORT", "test-port")
    monkeypatch.setenv("ARDUINO_VERIFY_SIG", "true")
    hw = HardwareManager()
    hw._stop_event.set()
    hw._serial_thread.join(timeout=1)
    clock = [100.0]
    monkeypatch.setattr(sensors_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    try:
        yield hw, clock
    finally:
        hw.close()


def packet(**changes):
    data = dict(temp=24.5, hum=51.0, gas=140, pir=1, temp_valid=True,
                hum_valid=True, climate_age_ms=0, door_open=False)
    data.update(changes)
    data["sig"] = (int(data["temp"]) + int(data["hum"]) + data["gas"] + data["pir"]) ^ 0x5A
    return json.dumps(data)


def test_grace_periods_invalid_packets_rfid_and_recovery(physical):
    hw, clock = physical
    values, connection = hw.get_real_sensor_state()
    assert all(value is None for value in values.values())
    assert connection["connected"] is False
    assert hw._process_arduino_line(packet())
    original, connection = hw.get_real_sensor_state()
    assert connection["connected"] is True
    assert original["motion_detected"] is True
    assert original["door_open"] is False

    clock[0] = 101.9
    assert hw.get_real_sensor_state()[1]["connected"] is True
    clock[0] = 102.0
    assert hw.get_real_sensor_state()[1]["connected"] is False
    assert hw.get_real_sensor_state()[0] == original

    assert hw._process_arduino_line('{"rfid_uid":"ABC", "auth":"UNLOCKED"}')
    assert not hw._process_arduino_line('{"temp":24,"hum":50,"gas":140,"pir":0,"sig":0}')
    clock[0] = 104.999
    assert hw.get_real_sensor_state()[0] == original
    clock[0] = 105.0
    assert all(value is None for value in hw.get_real_sensor_state()[0].values())
    assert hw._process_arduino_line(packet(temp=26.0, pir=0, door_open=True))
    values, connection = hw.get_real_sensor_state()
    assert connection["connected"] is True
    assert values["temperature"] == 26.0
    assert values["motion_detected"] is False
    assert values["door_open"] is True


def test_legacy_defaults_missing_door_and_old_climate_are_not_real_readings(physical):
    hw, clock = physical
    data = json.loads(packet())
    for key in ("door_open", "temp_valid", "hum_valid", "climate_age_ms"):
        data.pop(key)
    assert hw._process_arduino_line(json.dumps(data))
    values, _ = hw.get_real_sensor_state()
    assert values["temperature"] is None
    assert values["humidity"] is None
    assert values["door_open"] is None
    assert values["gas_level"] == 140.0

    assert hw._process_arduino_line(packet())
    clock[0] = 104.0
    assert hw._process_arduino_line(packet(climate_age_ms=4000))
    assert hw.get_real_sensor_state()[0]["temperature"] == 24.5
    clock[0] = 105.0
    assert hw._process_arduino_line(packet(climate_age_ms=5000))
    values, connection = hw.get_real_sensor_state()
    assert connection["connected"] is True
    assert values["temperature"] is None
    assert values["humidity"] is None
    assert values["gas_level"] == 140.0


def test_rest_and_websocket_deliver_real_state_and_age(physical, monkeypatch, tmp_path):
    hw, clock = physical
    monkeypatch.setattr("backend.main.HardwareManager", lambda **kwargs: hw)
    settings = Settings(data_dir=tmp_path, db_path=tmp_path / "test.db", snapshot_dir=tmp_path / "snapshots")
    with TestClient(create_app(settings=settings, prefer_synthetic_camera=True)) as client:
        assert all(v is None for v in client.get("/api/status").json()["sensors"].values())
        hw._process_arduino_line(packet(pir=0))
        with client.websocket_connect("/ws") as ws:
            state = ws.receive_json()["data"]
            assert state["sensors"]["temperature"] == 24.5
            assert state["sensors"]["motion_detected"] is False
            assert state["sensor_connection"]["connected"] is True
        clock[0] += 2
        state = client.get("/api/status").json()
        assert state["sensor_connection"]["connected"] is False
        assert state["sensors"]["temperature"] == 24.5
        clock[0] += 3
        assert all(v is None for v in client.get("/api/status").json()["sensors"].values())


def test_simulation_never_populates_physical_sensor_view():
    hw = HardwareManager(simulation_mode=True)
    try:
        hw.trigger_simulation("temp_spike", 35)
        hw.trigger_simulation("motion")
        values, connection = hw.get_real_sensor_state()
        assert all(v is None for v in values.values())
        assert connection["source"] == "unavailable"
    finally:
        hw.close()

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
from backend.rules import RulesEngine
from backend.ws_manager import WebSocketManager
from hardware.sensors import HardwareManager


@pytest.fixture
def physical(monkeypatch):
    class Serial:
        def __init__(self):
            self.written = []

        def write(self, data):
            self.written.append(data)

        def flush(self):
            pass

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


@pytest.mark.parametrize("automation_failure", [False, True])
def test_periodic_state_tracks_arduino_without_device_requests(physical, monkeypatch, tmp_path, automation_failure):
    hw, clock = physical
    snapshots = queue.Queue()

    async def record_broadcast(self, message):
        if message["type"] == "state_update":
            snapshots.put(message["data"])

    def fail_evaluate(self, **kwargs):
        raise RuntimeError("automation failure")

    def next_state(temperature):
        for _ in range(10):
            state = snapshots.get(timeout=2)
            if state["sensors"]["temperature"] == temperature:
                return state
        pytest.fail(f"No periodic update for temperature {temperature}")

    monkeypatch.setattr("backend.main.HardwareManager", lambda **kwargs: hw)
    monkeypatch.setattr(WebSocketManager, "broadcast", record_broadcast)
    if automation_failure:
        monkeypatch.setattr(RulesEngine, "evaluate", fail_evaluate)
    settings = Settings(data_dir=tmp_path, db_path=tmp_path / "test.db",
                        snapshot_dir=tmp_path / "snapshots", poll_interval_sec=0.02)
    hw._process_arduino_line(packet(pir=0))
    with TestClient(create_app(settings=settings, prefer_synthetic_camera=True)):
        assert next_state(24.5)["sensors"]["humidity"] == 51.0
        hw._process_arduino_line(packet(temp=25.0, hum=52.0, pir=0))
        assert next_state(25.0)["sensors"]["humidity"] == 52.0

        clock[0] += 5.0
        disconnected = next_state(None)
        assert not disconnected["sensor_connection"]["connected"]
        assert all(value is None for value in disconnected["sensors"].values())

        hw._process_arduino_line(packet(temp=26.0, hum=53.0, pir=0))
        recovered = next_state(26.0)
        assert recovered["sensor_connection"]["connected"]
        assert recovered["sensors"]["humidity"] == 53.0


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


def test_builtin_led_commands_and_confirmed_rest_ws_state(physical, monkeypatch, tmp_path):
    hw, _ = physical
    monkeypatch.setattr("backend.main.HardwareManager", lambda **kwargs: hw)
    settings = Settings(data_dir=tmp_path, db_path=tmp_path / "test.db", snapshot_dir=tmp_path / "snapshots")
    with TestClient(create_app(settings=settings, prefer_synthetic_camera=True)) as client:
        assert client.post("/api/devices/living_light", json={"state": True}).status_code == 200
        assert client.post("/api/devices/living_light", json={"state": False}).status_code == 200
        assert client.post("/api/devices/hallway_light", json={"state": True}).status_code == 200
        assert client.post("/api/devices/hallway_light", json={"state": False}).status_code == 200
        assert [c for c in hw._serial_conn.written if b"LIGHT_" in c] == [
            b"LIVING_LIGHT_ON\n", b"LIVING_LIGHT_OFF\n",
            b"HALLWAY_LIGHT_ON\n", b"HALLWAY_LIGHT_OFF\n",
        ]
        # A board confirmation overrides local assumptions, including after reset.
        for living, hallway in ((True, False), (False, True), (True, True), (False, False)):
            # Repeated telemetry represents multiple phases of the same pattern.
            for _ in range(3):
                assert hw._process_arduino_line(packet(living_light=living, hallway_light=hallway))
                devices = client.get("/api/status").json()["devices"]
                assert devices["living_light"] is living
                assert devices["hallway_light"] is hallway
            with client.websocket_connect("/ws") as ws:
                devices = ws.receive_json()["data"]["devices"]
                assert devices["living_light"] is living
                assert devices["hallway_light"] is hallway
        assert hw.get_devices()["door_lock"] is True
        assert hw.get_devices()["hallway_light"] is False


def test_bad_telemetry_and_gas_cannot_overwrite_builtin_led(physical):
    hw, _ = physical
    assert hw._process_arduino_line(packet(living_light=True, hallway_light=True))
    data = json.loads(packet(living_light=False, hallway_light=False))
    data["sig"] = 0
    assert not hw._process_arduino_line(json.dumps(data))
    assert hw.get_devices()["living_light"] is True
    assert hw.get_devices()["hallway_light"] is True
    assert hw._process_arduino_line(packet(living_light="false", hallway_light="false"))
    assert hw.get_devices()["living_light"] is True
    assert hw.get_devices()["hallway_light"] is True
    for light in ("living_light", "hallway_light"):
        hw._arduino_relay_device = light
        assert hw._process_arduino_line(packet(gas=520, living_light=False, hallway_light=False))
        assert hw.get_devices()[light] is False


def test_door_timeout_retries_until_confirmed_and_rejects_bad_values(physical):
    hw, clock = physical
    hw.configure_door_timeout(25)
    assert hw._serial_conn.written == [b"DOOR_TIMEOUT=25\n"]
    assert hw.door_unlock_seconds_applied is None
    hw.configure_door_timeout(25)
    assert len(hw._serial_conn.written) == 1
    clock[0] += 2
    hw.configure_door_timeout(25)
    assert len(hw._serial_conn.written) == 2
    assert hw._process_arduino_line(packet(door_unlock_seconds=25))
    assert hw.door_unlock_seconds_applied == 25
    clock[0] += 2
    hw.configure_door_timeout(25)
    assert len(hw._serial_conn.written) == 2
    for bad in (0, 121, -1, True, 2.5):
        with pytest.raises(ValueError):
            hw.configure_door_timeout(bad)
    assert hw._process_arduino_line(packet(door_unlock_seconds="10"))
    assert hw.door_unlock_seconds_applied == 25


@pytest.mark.parametrize("short_pulse", [False, True])
def test_real_pir_alone_reaches_hallway_command_without_camera_motion(physical, monkeypatch, tmp_path, short_pulse):
    hw, _ = physical
    monkeypatch.setattr("backend.main.HardwareManager", lambda **kwargs: hw)
    settings = Settings(data_dir=tmp_path, db_path=tmp_path / "test.db",
                        snapshot_dir=tmp_path / "snapshots", poll_interval_sec=0.02)
    hw._process_arduino_line(packet(pir=1, living_light=False, hallway_light=False))
    if short_pulse:
        hw._process_arduino_line(packet(pir=0, living_light=False, hallway_light=False))
    with TestClient(create_app(settings=settings, prefer_synthetic_camera=True)) as client:
        with client.websocket_connect("/ws") as ws:
            for _ in range(10):
                message = ws.receive_json()
                if message["type"] == "state_update" and message["data"]["devices"]["hallway_light"]:
                    break
            else:
                pytest.fail("PIR detection did not enable the hallway light")
        assert b"HALLWAY_LIGHT_ON\n" in hw._serial_conn.written
        events = client.get("/api/events").json()["events"]
        assert any(event["message"] == "Lumina din hol aprinsă de PIR" for event in events)


def test_pir_event_is_consumed_once_and_expires_without_extending_ui_readings(physical):
    hw, clock = physical
    hw._process_arduino_line(packet(pir=1))
    hw._process_arduino_line(packet(pir=0))
    assert hw.get_real_sensor_state()[0]["motion_detected"] is False
    assert hw.consume_pir_motion() is True
    assert hw.consume_pir_motion() is False
    hw._process_arduino_line(packet(pir=1))
    clock[0] += 2
    assert hw.consume_pir_motion() is False
    corrupt = json.loads(packet(pir=1))
    corrupt["sig"] = 0
    assert not hw._process_arduino_line(json.dumps(corrupt))
    assert hw.consume_pir_motion() is False


def test_settings_api_persists_validates_and_reports_arduino_confirmation(physical, monkeypatch, tmp_path):
    from backend.database import Database

    hw, _ = physical
    monkeypatch.setattr("backend.main.HardwareManager", lambda **kwargs: hw)
    settings = Settings(data_dir=tmp_path, db_path=tmp_path / "test.db", snapshot_dir=tmp_path / "snapshots")
    with TestClient(create_app(settings=settings, prefer_synthetic_camera=True)) as client:
        form = client.get("/api/settings").json()
        assert form["door_unlock_seconds"] == 10
        form.update(door_unlock_seconds=25, hallway_home_seconds=90, gas_fan_off_seconds=12)
        assert client.put("/api/settings", json=form).json() == form
        assert hw._serial_conn.written[-1] == b"DOOR_TIMEOUT=25\n"
        assert client.get("/api/status").json()["door_unlock_seconds_applied"] is None
        hw._process_arduino_line(packet(door_unlock_seconds=25))
        with client.websocket_connect("/ws") as ws:
            state = ws.receive_json()["data"]
            assert state["automation_settings"] == form
            assert state["door_unlock_seconds_applied"] == 25
        for field, invalid in (("door_unlock_seconds", 0), ("door_unlock_seconds", 121),
                               ("door_unlock_seconds", 2.5), ("hallway_home_seconds", 0),
                               ("hallway_manual_off_seconds", 3601), ("gas_fan_off_seconds", 0),
                               ("gas_fan_off_seconds", 3601), ("gas_fan_off_seconds", 2.5)):
            assert client.put("/api/settings", json={**form, field: invalid}).status_code == 422
        assert client.get("/api/settings").json() == form
    reopened = Database(settings.db_path)
    try:
        assert reopened.get_automation_settings().model_dump() == form
    finally:
        reopened.close()


def test_demo_mode_preserves_saved_settings_and_syncs_effective_door_timeout(physical, monkeypatch, tmp_path):
    from backend.database import Database

    hw, _ = physical
    monkeypatch.setattr("backend.main.HardwareManager", lambda **kwargs: hw)
    settings = Settings(data_dir=tmp_path, db_path=tmp_path / "test.db", snapshot_dir=tmp_path / "snapshots")
    with TestClient(create_app(settings=settings, prefer_synthetic_camera=True)) as client:
        normal = client.get("/api/settings").json()
        normal["door_unlock_seconds"] = 25
        client.put("/api/settings", json=normal)
        result = client.put("/api/demo", json={"enabled": True})
        assert result.status_code == 200
        effective = result.json()["effective_automation_settings"]
        assert effective["hallway_manual_off_seconds"] == 0
        assert effective["door_unlock_seconds"] == 5
        assert hw._serial_conn.written[-1] == b"DOOR_TIMEOUT=5\n"
        hw._process_arduino_line(packet(door_unlock_seconds=5))
        with client.websocket_connect("/ws") as ws:
            state = ws.receive_json()["data"]
            assert state["demo_mode"] is True
            assert state["automation_settings"] == normal
            assert state["effective_automation_settings"] == effective
            assert state["door_unlock_seconds_applied"] == 5
        # A separate database connection sees the persisted test-mode choice.
        reopened = Database(settings.db_path)
        try:
            assert reopened.get_demo_mode() is True
        finally:
            reopened.close()
        normal["door_unlock_seconds"] = 40
        normal["gas_fan_off_seconds"] = 3
        client.put("/api/settings", json=normal)
        assert client.get("/api/status").json()["effective_automation_settings"]["door_unlock_seconds"] == 5
        assert client.get("/api/status").json()["effective_automation_settings"]["gas_fan_off_seconds"] == 3
        assert client.put("/api/demo", json={"enabled": "true"}).status_code == 422
        result = client.put("/api/demo", json={"enabled": False}).json()
        assert result["effective_automation_settings"] == normal
        assert hw._serial_conn.written[-1] == b"DOOR_TIMEOUT=40\n"
        assert client.get("/api/status").json()["demo_mode"] is False

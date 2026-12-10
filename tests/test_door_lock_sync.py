import json
import queue
import sys
import types

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from hardware.sensors import HardwareManager


@pytest.fixture
def bridge(monkeypatch):
    class SerialBridge:
        def __init__(self, *args, **kwargs):
            self.lines = queue.Queue()
            self.written = []

        def readline(self):
            try:
                return self.lines.get(timeout=0.05)
            except queue.Empty:
                return b""

        def write(self, data):
            self.written.append(data)

        def flush(self):
            pass

        def close(self):
            pass

    serial = SerialBridge()
    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=lambda *a, **k: serial))
    monkeypatch.setenv("ARDUINO_SERIAL_PORT", "test-arduino")
    monkeypatch.delenv("ARDUINO_RELAY_DEVICE", raising=False)
    monkeypatch.setenv("ARDUINO_VERIFY_SIG", "true")
    return serial


def telemetry(auth, gas=257):
    return {"temp": 25.0, "hum": 31.0, "gas": gas, "pir": 1,
            "rfid": "D32CB70C", "auth": auth,
            "sig": (25 + 31 + gas + 1) ^ 0x5A}


@pytest.mark.parametrize("short_event", [False, True])
def test_serial_lock_changes_reach_rest_and_websocket(bridge, tmp_path, short_event):
    settings = Settings(data_dir=tmp_path, db_path=tmp_path / "test.db",
                        snapshot_dir=tmp_path / "snapshots", poll_interval_sec=0.02)
    app = create_app(settings=settings, prefer_synthetic_camera=True)
    with TestClient(app) as client:
        assert client.get("/api/health").json()["hardware_mode"] == "raspberry_pi"
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json()["data"]["devices"]["door_lock"] is True
            for auth, expected in [("UNLOCKED", False), ("LOCKED", True)]:
                payload = {"rfid_uid": "D32CB70C", "auth": auth} if short_event else telemetry(auth)
                bridge.lines.put((json.dumps(payload) + "\n").encode())
                for _ in range(30):
                    message = ws.receive_json()
                    if message["type"] == "state_update" and message["data"]["devices"]["door_lock"] is expected:
                        break
                else:
                    pytest.fail(f"Arduino {auth} never reached the WebSocket")
                assert client.get("/api/status").json()["devices"]["door_lock"] is expected


def test_corrupt_telemetry_cannot_change_lock(bridge):
    hw = HardwareManager()
    try:
        packet = telemetry("UNLOCKED")
        packet["sig"] = 0
        assert hw._process_arduino_line(json.dumps(packet)) is False
        assert hw.get_devices()["door_lock"] is True
        assert hw._process_arduino_line(json.dumps({"auth": "UNLOCKED"})) is False
        assert hw.get_devices()["door_lock"] is True
    finally:
        hw.close()


def test_gas_cannot_overwrite_door_state(bridge, monkeypatch):
    monkeypatch.setenv("ARDUINO_RELAY_DEVICE", "door_lock")
    hw = HardwareManager()
    try:
        assert hw._process_arduino_line(json.dumps(telemetry("UNLOCKED", gas=600))) is True
        assert hw.get_devices()["door_lock"] is False
    finally:
        hw.close()

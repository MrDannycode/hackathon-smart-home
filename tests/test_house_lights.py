"""Independent light commands and Arduino-confirmed REST/WebSocket states."""
import json
import queue
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from hardware.sensors import HardwareManager, LIGHT_DEVICE_IDS


@pytest.fixture
def physical_lights(monkeypatch):
    class Serial:
        def __init__(self):
            self.written = []

        def readline(self):
            try:
                return queue.Queue().get(timeout=0.01)
            except queue.Empty:
                return b''

        def write(self, data):
            self.written.append(data)

        def flush(self):
            pass

        def close(self):
            pass

    serial = Serial()
    monkeypatch.setenv('ARDUINO_SERIAL_PORT', 'fake-mega')
    monkeypatch.setitem(sys.modules, 'serial', SimpleNamespace(Serial=lambda *a, **k: serial))
    hw = HardwareManager()
    hw._stop_event.set()
    hw._serial_thread.join(timeout=1)
    try:
        yield hw, serial
    finally:
        hw.close()


def packet(**states):
    data = dict(temp=25.0, hum=31.0, gas=257, pir=0, sig=(25 + 31 + 257) ^ 0x5A)
    data.update(states)
    return json.dumps(data)


def test_each_light_api_uses_its_own_serial_command(physical_lights, monkeypatch, tmp_path):
    hw, serial = physical_lights
    monkeypatch.setattr('backend.main.HardwareManager', lambda **kwargs: hw)
    settings = Settings(data_dir=tmp_path, db_path=tmp_path / 'test.db', snapshot_dir=tmp_path / 'snapshots')
    expected = {name: False for name in LIGHT_DEVICE_IDS}
    with TestClient(create_app(settings=settings, prefer_synthetic_camera=True)) as client:
        for name in LIGHT_DEVICE_IDS:
            for enabled in (True, False):
                response = client.post(f'/api/devices/{name}', json={'state': enabled})
                assert response.status_code == 200
                assert serial.written[-1] == f"{name.upper()}_{'ON' if enabled else 'OFF'}\n".encode()
                expected[name] = enabled
                assert {key: response.json()['devices'][key] for key in LIGHT_DEVICE_IDS} == expected
        assert hw.get_devices()['door_lock'] is True


def test_board_reports_and_reset_update_all_six_lights(physical_lights, monkeypatch, tmp_path):
    hw, _ = physical_lights
    monkeypatch.setattr('backend.main.HardwareManager', lambda **kwargs: hw)
    settings = Settings(data_dir=tmp_path, db_path=tmp_path / 'test.db', snapshot_dir=tmp_path / 'snapshots')
    with TestClient(create_app(settings=settings, prefer_synthetic_camera=True)) as client:
        for states in (
            {name: i % 2 == 0 for i, name in enumerate(LIGHT_DEVICE_IDS)},
            {name: True for name in LIGHT_DEVICE_IDS},
            {name: False for name in LIGHT_DEVICE_IDS},
        ):
            assert hw._process_arduino_line(packet(**states))
            actual = client.get('/api/status').json()['devices']
            assert {name: actual[name] for name in LIGHT_DEVICE_IDS} == states
            with client.websocket_connect('/ws') as ws:
                actual = ws.receive_json()['data']['devices']
                assert {name: actual[name] for name in LIGHT_DEVICE_IDS} == states


@pytest.mark.parametrize('light', ['kitchen_light', 'bedroom_light', 'front_light', 'garden_light'])
def test_invalid_packets_and_gas_cannot_change_room_leds(physical_lights, light):
    hw, _ = physical_lights
    assert hw._process_arduino_line(packet(**{light: True}))
    corrupted = json.loads(packet(**{light: False}))
    corrupted['sig'] = 0
    assert not hw._process_arduino_line(json.dumps(corrupted))
    assert hw.get_devices()[light] is True
    assert hw._process_arduino_line(packet(**{light: 'false'}))
    assert hw.get_devices()[light] is True
    hw._arduino_relay_device = light
    assert hw._process_arduino_line(packet(gas=600, sig=(25 + 31 + 600) ^ 0x5A, **{light: False}))
    assert hw.get_devices()[light] is False

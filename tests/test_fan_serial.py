"""Ventilation output reporting, commands and gas automation over serial."""
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.config import Settings
from backend.database import Database
from backend.main import create_app
from backend.rules import RulesEngine
from test_house_lights import physical_lights, packet


def test_fan_api_commands_do_not_change_lock_or_lights(physical_lights, monkeypatch, tmp_path):
    hw, serial = physical_lights
    # A legacy relay mapping must not reroute the dedicated ventilation output.
    hw._arduino_relay_device = 'door_lock'
    monkeypatch.setattr('backend.main.HardwareManager', lambda **kwargs: hw)
    settings = Settings(data_dir=tmp_path, db_path=tmp_path / 'api.db', snapshot_dir=tmp_path / 'snapshots')
    before = hw.get_devices()
    with TestClient(create_app(settings=settings, prefer_synthetic_camera=True)) as client:
        for enabled, command in ((True, b'RELAY_ON\n'), (False, b'RELAY_OFF\n')):
            response = client.post('/api/devices/fan_relay', json={'state': enabled})
            assert response.status_code == 200
            assert serial.written[-1] == command
            assert response.json()['devices']['fan_relay'] is enabled
            assert {k: v for k, v in hw.get_devices().items() if k != 'fan_relay'} == {k: v for k, v in before.items() if k != 'fan_relay'}


def test_telemetry_confirms_fan_state_in_rest_and_ws(physical_lights, monkeypatch, tmp_path):
    hw, _ = physical_lights
    monkeypatch.setattr('backend.main.HardwareManager', lambda **kwargs: hw)
    settings = Settings(data_dir=tmp_path, db_path=tmp_path / 'api.db', snapshot_dir=tmp_path / 'snapshots')
    with TestClient(create_app(settings=settings, prefer_synthetic_camera=True)) as client:
        client.put('/api/rules/gas_leak_alert', json={'enabled': False})
        # Explicit OFF must win over the old gas>450 inferred state.
        for enabled in (True, False):
            assert hw._process_arduino_line(packet(gas=520, sig=(25 + 31 + 520) ^ 0x5A, fan_relay=enabled))
            assert client.get('/api/status').json()['devices']['fan_relay'] is enabled
            with client.websocket_connect('/ws') as ws:
                assert ws.receive_json()['data']['devices']['fan_relay'] is enabled


def test_gas_rule_sends_physical_command_and_delayed_off(physical_lights, monkeypatch, tmp_path):
    hw, serial = physical_lights
    clock = [100.0]
    monkeypatch.setattr('backend.rules.time', SimpleNamespace(monotonic=lambda: clock[0]))
    db = Database(tmp_path / 'rules.db')
    engine = RulesEngine(db, hw, SimpleNamespace(capture_snapshot=lambda prefix: None))
    try:
        assert hw._process_arduino_line(packet(gas=520, sig=(25 + 31 + 520) ^ 0x5A, fan_relay=False))
        engine.evaluate('home', hw.read_sensors(), hw.get_devices(), False)
        assert serial.written[-1] == b'RELAY_ON\n'
        assert hw._process_arduino_line(packet(gas=100, sig=(25 + 31 + 100) ^ 0x5A, fan_relay=True))
        engine.evaluate('home', hw.read_sensors(), hw.get_devices(), False)
        clock[0] += 8
        engine.evaluate('home', hw.read_sensors(), hw.get_devices(), False)
        assert serial.written[-1] == b'RELAY_OFF\n'
        assert hw.get_devices()['door_lock'] is True
    finally:
        db.close()

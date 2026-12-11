"""Blinking alarm lamp (Mega relay) and RFID card unlock of the kiosk sleep screen."""
import json

from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from hardware.sensors import HardwareManager
from test_house_lights import physical_lights, packet  # noqa: F401  (fixture)


def _settings(tmp_path, **extra):
    return Settings(data_dir=tmp_path, db_path=tmp_path / 'test.db', snapshot_dir=tmp_path / 'snapshots', **extra)


def _lamp_commands(serial):
    return [w for w in serial.written if w.startswith(b'ALARM_LAMP')]


def test_alarm_lamp_follows_sos_and_reset(physical_lights, monkeypatch, tmp_path):
    hw, serial = physical_lights
    monkeypatch.setattr('backend.main.HardwareManager', lambda **kwargs: hw)
    with TestClient(create_app(settings=_settings(tmp_path), prefer_synthetic_camera=True)) as client:
        assert client.post('/api/sos').status_code == 200
        assert _lamp_commands(serial)[-1] == b'ALARM_LAMP_ON\n'
        assert client.get('/api/status').json()['alarm_lamp'] is True

        # Telemetry confirms it: no repeated commands while the board agrees.
        assert hw._process_arduino_line(packet(alarm_lamp=True))
        sent = len(_lamp_commands(serial))
        hw.set_alarm_lamp(True)
        assert len(_lamp_commands(serial)) == sent

        assert client.post('/api/alarm/reset').status_code == 200
        assert _lamp_commands(serial)[-1] == b'ALARM_LAMP_OFF\n'
        assert client.get('/api/status').json()['alarm_lamp'] is False


def test_alarm_lamp_resent_after_board_reset(physical_lights, monkeypatch):
    hw, serial = physical_lights
    clock = [100.0]
    monkeypatch.setattr('hardware.sensors.time.monotonic', lambda: clock[0])
    hw.set_alarm_lamp(True)
    assert hw._process_arduino_line(packet(alarm_lamp=True))
    # Board reset mid-alarm: telemetry now says the lamp is off.
    assert hw._process_arduino_line(packet(alarm_lamp=False))
    clock[0] += 1.5
    hw.set_alarm_lamp(True)
    assert _lamp_commands(serial)[-1] == b'ALARM_LAMP_ON\n'
    assert len(_lamp_commands(serial)) == 2


def test_arduino_card_scan_logged_and_broadcast(physical_lights, monkeypatch, tmp_path):
    hw, _ = physical_lights
    monkeypatch.setattr('backend.main.HardwareManager', lambda **kwargs: hw)
    with TestClient(create_app(settings=_settings(tmp_path), prefer_synthetic_camera=True)) as client:
        with client.websocket_connect('/ws') as ws:
            ws.receive_json()  # initial state
            event = {'rfid_uid': 'D32CB70C', 'access': 'GRANTED', 'auth': 'UNLOCKED'}
            assert hw._process_arduino_line(json.dumps(event))
            # Telemetry repeats the last UID; it must not count as a new scan.
            assert hw._process_arduino_line(packet(rfid='D32CB70C', auth='UNLOCKED'))
            scans = []
            for _ in range(10):
                msg = ws.receive_json()
                if msg['type'] == 'rfid_scan':
                    scans.append(msg['data'])
                if msg['type'] == 'security_event':
                    assert msg['data']['event_type'] == 'rfid_granted'
                    assert 'D32CB70C' not in msg['data']['message']
                    break
            assert scans == [{'granted': True, 'event_id': scans[0]['event_id']}]
        events = client.get('/api/events').json()['events']
        assert [e['event_type'] for e in events].count('rfid_granted') == 1


def test_denied_card_is_logged_as_warning():
    hw = HardwareManager(simulation_mode=True)
    try:
        assert hw._process_arduino_line(json.dumps({'rfid_uid': 'AABBCCDD', 'access': 'DENIED', 'auth': 'LOCKED'}))
        assert [s['granted'] for s in hw.consume_card_scans()] == [False]
        assert hw.consume_card_scans() == []
    finally:
        hw.close()


def test_kiosk_settings_and_pin_fallback(tmp_path):
    settings = _settings(tmp_path, remote_pin='4321')
    with TestClient(create_app(settings=settings, simulation_mode=True, prefer_synthetic_camera=True)) as client:
        status = client.get('/api/status').json()
        assert status['kiosk_card_lock'] is True
        assert status['kiosk_auto_sleep_seconds'] == 120
        assert client.post('/api/kiosk/unlock', json={'pin': '0000'}).status_code == 401
        assert client.post('/api/kiosk/unlock', json={'pin': '4321'}).json() == {'ok': True}
        types = [e['event_type'] for e in client.get('/api/events').json()['events']]
        assert 'kiosk_pin_denied' in types and 'kiosk_pin_unlock' in types
        for _ in range(5):
            client.post('/api/kiosk/unlock', json={'pin': '0000'})
        assert client.post('/api/kiosk/unlock', json={'pin': '4321'}).status_code == 429


def test_card_lock_can_be_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv('KIOSK_CARD_LOCK', '0')
    with TestClient(create_app(settings=_settings(tmp_path), simulation_mode=True, prefer_synthetic_camera=True)) as client:
        assert client.get('/api/status').json()['kiosk_card_lock'] is False


def test_simulated_card_scan(tmp_path):
    with TestClient(create_app(settings=_settings(tmp_path), simulation_mode=True, prefer_synthetic_camera=True)) as client:
        with client.websocket_connect('/ws') as ws:
            ws.receive_json()
            assert client.post('/api/simulate', json={'event': 'card'}).status_code == 200
            for _ in range(10):
                msg = ws.receive_json()
                if msg['type'] == 'rfid_scan':
                    assert msg['data']['granted'] is True
                    break
            else:
                raise AssertionError('no rfid_scan message')

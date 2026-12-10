"""Exercise disconnects and retries without hardware or real-time waits."""
import json
import logging
import sys
import types

import pytest

import hardware.sensors as sensors


class Clock:
    now = 100.0

    def monotonic(self):
        return self.now


class Stop:
    def __init__(self, clock):
        self.stopped = False
        self.waits = []
        self.clock = clock

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, seconds):
        self.waits.append(seconds)
        self.clock.now += seconds
        return self.stopped


@pytest.mark.parametrize('failure', ['unplugged', 'silent', 'invalid', 'rfid_only'])
def test_retry_until_valid_telemetry_after_connection_loss(monkeypatch, caplog, failure):
    hw = sensors.HardwareManager(simulation_mode=True)
    clock = Clock()
    stop = Stop(clock)
    monkeypatch.setattr(sensors, 'time', clock)
    hw._stop_event = stop
    hw._is_pi = True
    hw._arduino_active = True
    hw._last_telemetry_at = clock.now
    hw._door_timeout_applied = 30
    hw._door_timeout_last_sent = (30, clock.now)

    class LostConnection:
        closed = False

        def readline(self):
            clock.now += 1
            if failure == 'unplugged':
                raise OSError('USB disconnected')
            if failure == 'invalid':
                return b'{"temp":25,"hum":31,"gas":257,"pir":1,"sig":0}\n'
            if failure == 'rfid_only':
                return b'{"rfid_uid":"D32CB70C","auth":"LOCKED"}\n'
            return b''

        def close(self):
            self.closed = True

    class RestoredConnection:
        def __init__(self):
            self.reads = 0

        def readline(self):
            self.reads += 1
            clock.now += 0.1
            if self.reads == 1:
                return b'{"temp":25,"hum":31,"gas":257,"pir":1,"auth":"UNLOCKED","sig":352}\n'
            stop.set()
            return b''

        def close(self):
            pass

    old = LostConnection()
    restored = RestoredConnection()
    hw._serial_conn = old
    attempts = []
    discoveries = []

    def discover():
        discoveries.append(True)
        return ['COM3' if len(discoveries) < 3 else 'COM6']

    def open_port(port, baudrate, timeout):
        attempts.append(port)
        # Ensure link/settings are invalidated before trying to reconnect.
        assert hw._last_telemetry_at is None
        assert hw._door_timeout_applied is None
        assert hw._door_timeout_last_sent is None
        if len(attempts) < 3:
            raise OSError('port unavailable')
        return restored

    monkeypatch.setattr(hw, '_candidate_serial_ports', discover)
    monkeypatch.setitem(sys.modules, 'serial', types.SimpleNamespace(Serial=open_port))
    with caplog.at_level(logging.INFO):
        hw._arduino_serial_loop()
    assert old.closed
    assert attempts == ['COM3', 'COM3', 'COM6']
    assert stop.waits == [1.0, 1.0, 1.0]
    assert hw._serial_conn is restored
    assert hw.get_devices()['door_lock'] is False
    assert hw.get_real_sensor_state()[1]['connected'] is True
    assert 'Arduino connection lost' in caplog.text
    assert 'Arduino communication confirmed' in caplog.text
    hw.close()


def test_write_failure_drops_link_without_replaying_unlock(monkeypatch):
    hw = sensors.HardwareManager(simulation_mode=True)

    class BrokenWriter:
        writes = []
        closed = False

        def write(self, payload):
            self.writes.append(payload)
            raise OSError('USB disconnected')

        def close(self):
            self.closed = True

    conn = BrokenWriter()
    hw._serial_conn = conn
    hw._send_arduino_command('UNLOCK')
    assert conn.closed
    assert conn.writes == [b'UNLOCK\n']
    assert hw._serial_conn is None
    hw._send_arduino_command('UNLOCK')
    assert conn.writes == [b'UNLOCK\n']
    hw.close()

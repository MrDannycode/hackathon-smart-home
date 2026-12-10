"""USB discovery on startup, delayed attachment and port changes."""
import sys
import types

import pytest

import hardware.sensors as sensors

# Keep the actual discovery implementation before conftest isolates USB devices.
discover_ports = sensors.HardwareManager._candidate_serial_ports


class DeferredThread:
    def __init__(self, target, **kwargs):
        self.target = target
        self.started = False

    def start(self):
        self.started = True

    def is_alive(self):
        return False


@pytest.mark.parametrize('on_pi', [False, True])
def test_board_attached_after_startup_is_found(monkeypatch, on_pi):
    monkeypatch.setattr(sensors, 'threading', types.SimpleNamespace(
        RLock=__import__('threading').RLock,
        Lock=__import__('threading').Lock,
        Event=__import__('threading').Event,
        Thread=DeferredThread,
    ))
    monkeypatch.setattr(sensors, 'detect_raspberry_pi', lambda: on_pi)
    calls = []

    def candidates(self):
        calls.append(True)
        return [] if len(calls) < 3 else ['COM8']

    monkeypatch.setattr(sensors.HardwareManager, '_candidate_serial_ports', candidates)
    hw = sensors.HardwareManager()
    try:
        assert hw._serial_thread is not None
        assert hw._serial_thread.started
        assert hw._gpio_relays == {}
        assert hw.get_real_sensor_state()[1]['connected'] is False

        class Connected:
            reads = 0
            closed = False

            def readline(self):
                self.reads += 1
                if self.reads == 1:
                    return b'{"temp":25,"hum":31,"gas":257,"pir":1,"auth":"UNLOCKED","sig":352}\n'
                hw._stop_event.set()
                return b''

            def close(self):
                self.closed = True

        conn = Connected()
        opened = []

        def open_port(port, **kwargs):
            opened.append(port)
            return conn

        monkeypatch.setitem(sys.modules, 'serial', types.SimpleNamespace(Serial=open_port))
        # Skip real retry delays; actual reads and parsing still run.
        monkeypatch.setattr(hw._stop_event, 'wait', lambda seconds: None)
        hw._serial_thread.target()
        assert opened == ['COM8']
        assert hw.is_simulation is False
        assert hw.get_real_sensor_state()[1]['connected'] is True
        assert hw.get_devices()['door_lock'] is False
        hw.close()
        assert conn.closed
    finally:
        hw.close()


@pytest.mark.parametrize('mode', [True, None])
def test_explicit_simulation_does_not_open_usb(monkeypatch, mode):
    if mode is None:
        monkeypatch.setenv('SIMULATION_MODE', 'true')
    monkeypatch.setenv('ARDUINO_SERIAL_PORT', 'COM3')

    def unexpected(self):
        pytest.fail('Simulation must not discover serial hardware')

    monkeypatch.setattr(sensors.HardwareManager, '_candidate_serial_ports', unexpected)
    hw = sensors.HardwareManager(simulation_mode=mode)
    try:
        assert hw.is_simulation
        assert hw._serial_thread is None
    finally:
        hw.close()


def test_old_configured_port_does_not_hide_new_usb_port(monkeypatch):
    ports = [
        types.SimpleNamespace(device='COM8', description='USB Serial Device', manufacturer='Microsoft'),
        types.SimpleNamespace(device='COM8', description='Arduino Mega', manufacturer='Arduino'),
        types.SimpleNamespace(device='COM4', description='Bluetooth link', manufacturer='Microsoft'),
    ]
    serial = types.ModuleType('serial')
    tools = types.ModuleType('serial.tools')
    listing = types.ModuleType('serial.tools.list_ports')
    listing.comports = lambda: ports
    tools.list_ports = listing
    serial.tools = tools
    monkeypatch.setitem(sys.modules, 'serial', serial)
    monkeypatch.setitem(sys.modules, 'serial.tools', tools)
    monkeypatch.setitem(sys.modules, 'serial.tools.list_ports', listing)
    hw = sensors.HardwareManager(simulation_mode=True)
    hw._arduino_port_override = 'COM3'
    try:
        assert discover_ports(hw)[:2] == ['COM3', 'COM8']
        assert discover_ports(hw).count('COM8') == 1
        assert 'COM4' not in discover_ports(hw)
    finally:
        hw.close()

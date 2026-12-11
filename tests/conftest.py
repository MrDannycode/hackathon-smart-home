"""Keep automated tests isolated from Arduino boards attached to the laptop."""

import pytest

from hardware.sensors import HardwareManager


@pytest.fixture(autouse=True)
def isolate_telegram(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)


@pytest.fixture(autouse=True)
def isolate_audio(monkeypatch):
    # Tests must never play sounds or touch Bluetooth.
    monkeypatch.setenv("AUDIO_ENABLED", "0")
    monkeypatch.delenv("AUDIO_BT_MAC", raising=False)


@pytest.fixture(autouse=True)
def isolate_serial_hardware(monkeypatch):
    monkeypatch.delenv("ARDUINO_SERIAL_PORT", raising=False)
    monkeypatch.delenv("SIMULATION_MODE", raising=False)
    # Serial tests supply a fake module and explicitly select its test port.
    monkeypatch.setattr(
        HardwareManager, "_candidate_serial_ports",
        lambda self: [self._arduino_port_override] if self._arduino_port_override else [],
    )
    try:
        import serial
    except ImportError:
        return

    def reject_physical_port(*args, **kwargs):
        raise RuntimeError("Tests must use a fake serial connection")

    monkeypatch.setattr(serial, "Serial", reject_physical_port)

"""Gas ventilation recovery timing and interaction with other fan commands."""

from types import SimpleNamespace

import pytest

from backend.database import Database
from backend.rules import RulesEngine


@pytest.fixture
def ventilation(tmp_path, monkeypatch):
    db = Database(tmp_path / "fan.db")
    devices = dict(living_light=False, hallway_light=False, fan_relay=False, door_lock=True)
    writes = []

    def set_device(device, state):
        devices[device] = state
        writes.append((device, state))
        return dict(devices)

    engine = RulesEngine(db, SimpleNamespace(set_device=set_device),
                         SimpleNamespace(capture_snapshot=lambda prefix: None))
    clock = [100.0]
    monkeypatch.setattr("backend.rules.time", SimpleNamespace(monotonic=lambda: clock[0]))

    def evaluate(gas, temp=24):
        return engine.evaluate("home", dict(temperature=temp, humidity=50, gas_level=gas,
                               motion_detected=False, door_open=False), devices, False)

    try:
        yield db, devices, writes, clock, evaluate
    finally:
        db.close()


def test_gas_fan_stops_after_eight_seconds_below_threshold(ventilation):
    db, devices, writes, clock, evaluate = ventilation
    evaluate(400)
    assert devices["fan_relay"] is True
    clock[0] += 1
    evaluate(299)
    clock[0] += 7.999
    evaluate(299)
    assert devices["fan_relay"] is True
    clock[0] += 0.001
    events = evaluate(299)
    assert devices["fan_relay"] is False
    assert writes == [("fan_relay", True), ("fan_relay", False)]
    assert any(event.event_type == "auto_fan_off" for event in events)
    # Ventilation recovery does not dismiss the security alarm.
    assert db.get_alarm_active() is True


@pytest.mark.parametrize("interruption", [301, 300, None])
def test_new_spike_equality_or_missing_reading_resets_recovery(ventilation, interruption):
    _, devices, _, clock, evaluate = ventilation
    evaluate(400)
    evaluate(250)
    clock[0] += 7
    evaluate(interruption)
    clock[0] += 1
    evaluate(250)
    clock[0] += 7
    evaluate(250)
    assert devices["fan_relay"] is True
    clock[0] += 1
    evaluate(250)
    assert devices["fan_relay"] is False


def test_high_temperature_keeps_fan_running_and_missing_temp_preserves_demand(ventilation):
    _, devices, _, clock, evaluate = ventilation
    evaluate(400, temp=30)
    evaluate(200, temp=30)
    clock[0] += 8
    evaluate(200, temp=30)
    assert devices["fan_relay"] is True
    clock[0] += 1
    evaluate(200, temp=None)
    assert devices["fan_relay"] is True
    evaluate(200, temp=24)
    assert devices["fan_relay"] is False


def test_manual_fan_is_not_stopped_without_a_gas_event(ventilation):
    _, devices, writes, clock, evaluate = ventilation
    devices["fan_relay"] = True
    evaluate(200)
    clock[0] += 30
    evaluate(200)
    assert devices["fan_relay"] is True
    assert writes == []


def test_custom_threshold_and_disabled_gas_rule(ventilation):
    db, devices, _, clock, evaluate = ventilation
    db.update_rule("gas_leak_alert", enabled=True, threshold=500)
    evaluate(450)
    assert devices["fan_relay"] is False
    evaluate(550)
    assert devices["fan_relay"] is True
    evaluate(450)
    clock[0] += 8
    evaluate(450)
    assert devices["fan_relay"] is False
    db.update_rule("gas_leak_alert", enabled=False)
    evaluate(900)
    assert devices["fan_relay"] is False


@pytest.mark.parametrize("delay,demo", [(3, False), (12, True)])
def test_configured_fan_delay_applies_in_normal_and_test_modes(ventilation, delay, demo):
    db, devices, _, clock, evaluate = ventilation
    db.set_automation_settings(db.get_automation_settings().model_copy(update={"gas_fan_off_seconds": delay}))
    db.set_demo_mode(demo)
    assert db.get_effective_automation_settings().gas_fan_off_seconds == delay
    evaluate(400)
    evaluate(200)
    clock[0] += delay - 1
    evaluate(200)
    assert devices["fan_relay"] is True
    clock[0] += 1
    events = evaluate(200)
    assert devices["fan_relay"] is False
    assert any(f"{delay} secunde" in event.message for event in events)


def test_editing_delay_affects_existing_gas_recovery_countdown(ventilation):
    db, devices, _, clock, evaluate = ventilation
    evaluate(400)
    evaluate(200)
    clock[0] += 4
    evaluate(200)
    assert devices["fan_relay"] is True
    db.set_automation_settings(db.get_automation_settings().model_copy(update={"gas_fan_off_seconds": 3}))
    evaluate(200)
    assert devices["fan_relay"] is False

"""Hallway inactivity, manual controls, loss of data and alarm independence."""

from types import SimpleNamespace

import pytest

from backend.database import Database
from backend.rules import RulesEngine


@pytest.fixture
def hallway(tmp_path, monkeypatch):
    db = Database(tmp_path / "rules.db")
    devices = {"living_light": False, "hallway_light": False, "fan_relay": False, "door_lock": True}
    writes = []

    def set_device(device, state):
        writes.append((device, state))
        devices[device] = state
        return dict(devices)

    hw = SimpleNamespace(set_device=set_device)
    camera = SimpleNamespace(capture_snapshot=lambda prefix: None)
    engine = RulesEngine(db, hw, camera)
    clock = [100.0]
    monkeypatch.setattr("backend.rules.time", SimpleNamespace(monotonic=lambda: clock[0]))

    def evaluate(mode="home", motion=False, camera_motion=False, available=True):
        return engine.evaluate(
            mode, {"temperature": None, "humidity": None, "gas_level": None,
                   "motion_detected": motion, "door_open": None},
            devices, camera_motion, motion_inputs_available=available,
        )

    try:
        yield engine, db, devices, writes, clock, evaluate
    finally:
        db.close()


@pytest.mark.parametrize("mode,timeout", [("home", 60), ("night", 30), ("away", 30)])
def test_motion_extends_light_then_inactivity_turns_it_off(hallway, mode, timeout):
    engine, db, devices, writes, clock, evaluate = hallway
    evaluate(mode, motion=True)
    assert devices["hallway_light"] is True
    clock[0] += timeout - 1
    evaluate(mode)
    assert devices["hallway_light"] is True
    # A new camera detection restarts the full inactivity period.
    evaluate(mode, camera_motion=True)
    clock[0] += timeout - 1
    evaluate(mode)
    assert devices["hallway_light"] is True
    clock[0] += 1
    evaluate(mode)
    assert devices["hallway_light"] is False
    assert devices["living_light"] is False
    assert all(device == "hallway_light" for device, _ in writes)
    assert db.get_alarm_active() is (mode == "away")


def test_manual_on_times_out_and_manual_off_suppresses_reactivation(hallway):
    engine, _, devices, _, clock, evaluate = hallway
    devices["living_light"] = True
    devices["hallway_light"] = True
    engine.manual_hallway_control(True)
    evaluate()
    clock[0] += 60
    evaluate()
    assert devices["hallway_light"] is False
    assert devices["living_light"] is True
    engine.manual_hallway_control(False)
    clock[0] += 29
    evaluate(motion=True)
    assert devices["hallway_light"] is False
    clock[0] += 1
    evaluate(motion=True)
    assert devices["hallway_light"] is True


def test_connection_loss_pauses_inactivity_until_recovery(hallway):
    _, _, devices, _, clock, evaluate = hallway
    evaluate(motion=True)
    clock[0] += 20
    evaluate()
    # Even long silence must not be interpreted as an empty room.
    clock[0] += 1
    evaluate(available=False)
    clock[0] += 300
    evaluate(available=False)
    assert devices["hallway_light"] is True
    evaluate(available=True)
    clock[0] += 39
    evaluate()
    assert devices["hallway_light"] is True
    clock[0] += 1
    evaluate()
    assert devices["hallway_light"] is False


def test_settings_and_mode_changes_affect_timeout_and_disabled_night_rule(hallway):
    _, db, devices, _, clock, evaluate = hallway
    db.update_rule("night_hallway_motion", enabled=False)
    evaluate("night", motion=True)
    assert devices["hallway_light"] is False
    # Home lighting is independent from the night rule switch.
    evaluate("home", motion=True)
    assert devices["hallway_light"] is True
    clock[0] += 12
    evaluate("home")
    db.set_automation_settings(db.get_automation_settings().model_copy(update={"hallway_home_seconds": 12}))
    evaluate("home")
    assert devices["hallway_light"] is False


def test_camera_synthetic_and_stale_frames_do_not_count_as_real_motion(tmp_path, monkeypatch):
    from hardware.camera import CameraManager

    clock = [100.0]
    monkeypatch.setattr("hardware.camera.time", SimpleNamespace(monotonic=lambda: clock[0]))
    camera = CameraManager(snapshot_dir=tmp_path, prefer_synthetic=True)
    camera.set_simulated_motion(10)
    assert camera.get_real_motion() == (False, False)
    camera._backend_name = "picamera2"
    camera._motion_detected = True
    camera._last_real_frame_at = clock[0]
    assert camera.get_real_motion() == (True, True)
    clock[0] += 2
    assert camera.get_real_motion() == (False, False)
    camera._backend_name = "synthetic"
    assert camera.has_physical_camera is True
    assert camera.get_real_motion() == (False, False)


@pytest.mark.parametrize("mode,timeout", [("home", 10), ("night", 5), ("away", 5)])
def test_demo_short_timeouts_and_no_manual_off_suppression(hallway, mode, timeout):
    engine, db, devices, _, clock, evaluate = hallway
    normal = db.get_automation_settings()
    engine.manual_hallway_control(False)  # Existing normal-mode 30s pause.
    db.set_demo_mode(True)
    evaluate(mode, motion=True)
    assert devices["hallway_light"] is True
    devices["hallway_light"] = False
    engine.manual_hallway_control(False)
    evaluate(mode, motion=True)  # No waiting after manual OFF in test mode.
    assert devices["hallway_light"] is True
    clock[0] += timeout - 1
    evaluate(mode)
    assert devices["hallway_light"] is True
    clock[0] += 1
    evaluate(mode)
    assert devices["hallway_light"] is False
    assert db.get_automation_settings() == normal
    db.set_demo_mode(False)
    assert db.get_effective_automation_settings() == normal
    engine.manual_hallway_control(False)
    evaluate(mode, motion=True)
    assert devices["hallway_light"] is False

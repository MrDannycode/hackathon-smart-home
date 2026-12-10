"""Fall / inactivity detection (anonymous metadata only) and the SOS endpoint."""

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.database import Database
from backend.main import create_app
from backend.rules import RulesEngine
from hardware.camera import CameraManager
from hardware.vision import ActivityAnalyzer

H, W = 90, 160


def scene(person: str | None) -> np.ndarray:
    img = np.full((H, W, 3), 70, dtype=np.uint8)
    if person == "standing":
        img[20:75, 70:90] = 235
    elif person == "lying":
        img[62:78, 40:115] = 235
    return img


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def run(an: ActivityAnalyzer, clock: Clock, person: str | None, seconds: float, step: float = 0.25) -> None:
    for _ in range(int(seconds / step)):
        clock.t += step
        an.update(scene(person))


@pytest.fixture
def analyzer():
    clock = Clock()
    an = ActivityAnalyzer(clock=clock)
    run(an, clock, None, 8)  # learn empty room
    return an, clock


def test_empty_room_has_no_person_and_no_fall(analyzer):
    an, clock = analyzer
    run(an, clock, None, 5)
    meta = an.snapshot()
    assert meta["person_detected"] is False and meta["fall_alert"] is False


def test_standing_then_lying_triggers_fall(analyzer):
    an, clock = analyzer
    run(an, clock, "standing", 2)
    assert an.snapshot()["posture"] == "upright"
    run(an, clock, "lying", 1)
    assert an.snapshot()["fall_alert"] is False  # not yet confirmed
    run(an, clock, "lying", 5)
    meta = an.snapshot()
    assert meta["posture"] == "lying" and meta["fall_alert"] is True


def test_lying_without_prior_upright_is_not_a_fall(analyzer):
    an, clock = analyzer
    run(an, clock, "lying", 10)
    assert an.snapshot()["fall_alert"] is False


def test_getting_up_clears_fall(analyzer):
    an, clock = analyzer
    run(an, clock, "standing", 2)
    run(an, clock, "lying", 6)
    assert an.snapshot()["fall_alert"] is True
    run(an, clock, "standing", 4)
    assert an.snapshot()["fall_alert"] is False


def test_inactivity_grows_without_motion_and_resets(analyzer):
    an, clock = analyzer
    run(an, clock, None, 20)
    assert an.snapshot()["inactivity_seconds"] >= 15
    run(an, clock, "standing", 1)
    run(an, clock, None, 0.5)
    assert an.snapshot()["inactivity_seconds"] < 15


def test_synthetic_camera_simulated_fall_goes_through_pipeline(tmp_path):
    clock = Clock()
    cam = CameraManager(tmp_path, prefer_synthetic=True, clock=clock)
    for _ in range(40):
        clock.t += 0.25
        cam._render_synthetic_jpeg()
    assert cam.get_activity()["fall_alert"] is False
    cam.simulate_fall(duration_sec=30)
    for _ in range(48):
        clock.t += 0.25
        cam._render_synthetic_jpeg()
    meta = cam.get_activity()
    assert meta["fall_alert"] is True and meta["simulated"] is True
    cam.reset_simulation()
    assert cam.get_activity()["fall_alert"] is False


def _engine(tmp_path):
    db = Database(tmp_path / "f.db")
    engine = RulesEngine(
        db, SimpleNamespace(set_device=lambda *a: None),
        SimpleNamespace(capture_snapshot=lambda prefix: None),
    )
    devices = dict(living_light=False, hallway_light=False, fan_relay=False, door_lock=True)
    return db, engine, devices


def _eval(engine, devices, meta=None, mode="home"):
    sensors = dict(temperature=22, humidity=50, gas_level=10, motion_detected=False, door_open=False)
    return engine.evaluate(mode, sensors, devices, False, True, camera_meta=meta)


def test_fall_rule_raises_critical_event_without_snapshot(tmp_path):
    db, engine, devices = _engine(tmp_path)
    try:
        events = _eval(engine, devices, {"fall_alert": True, "motion_level": 0.0})
        fall = [e for e in events if e.event_type == "fall_alert"]
        assert len(fall) == 1 and fall[0].severity == "critical"
        assert fall[0].snapshot_filename is None
        assert db.get_alarm_active() is True
        # cooldown: no duplicate on the next tick
        assert not [e for e in _eval(engine, devices, {"fall_alert": True}) if e.event_type == "fall_alert"]
    finally:
        db.close()


def test_disabled_fall_rule_is_ignored(tmp_path):
    db, engine, devices = _engine(tmp_path)
    try:
        db.update_rule("fall_alert", enabled=False)
        assert not [e for e in _eval(engine, devices, {"fall_alert": True}) if e.event_type == "fall_alert"]
    finally:
        db.close()


def test_simulated_inactivity_warns_then_escalates(tmp_path):
    db, engine, devices = _engine(tmp_path)
    try:
        db.set_demo_mode(True)
        engine.simulate_inactivity()
        events = _eval(engine, devices)
        assert [e.severity for e in events if e.event_type == "inactivity_alert"] == ["critical"]
        assert db.get_alarm_active() is True
    finally:
        db.close()


def test_no_inactivity_alert_in_away_mode(tmp_path):
    db, engine, devices = _engine(tmp_path)
    try:
        db.set_demo_mode(True)
        engine.simulate_inactivity()
        assert not [e for e in _eval(engine, devices, mode="away") if e.event_type == "inactivity_alert"]
    finally:
        db.close()


def _client(tmp_path: Path):
    cfg = Settings(
        enable_remote_pin=False, remote_pin="4321", session_secret="test-secret-key-for-hmac",
        data_dir=tmp_path, db_path=tmp_path / "t.db", snapshot_dir=tmp_path / "snaps",
        poll_interval_sec=0.15,
    )
    return TestClient(create_app(cfg, simulation_mode=True, prefer_synthetic_camera=True))


def test_sos_endpoint_creates_critical_event_and_alarm(tmp_path):
    with _client(tmp_path) as client:
        resp = client.post("/api/sos")
        assert resp.status_code == 200
        assert resp.json()["event"]["event_type"] == "sos_emergency"
        status = client.get("/api/status").json()
        assert status["alarm_active"] is True
        assert any(e["event_type"] == "sos_emergency" and e["severity"] == "critical"
                   for e in status["recent_events"])


def test_status_exposes_camera_meta_and_simulate_accepts_fall(tmp_path):
    with _client(tmp_path) as client:
        meta = client.get("/api/status").json()["camera_meta"]
        assert set(meta) >= {"person_detected", "motion_level", "inactivity_seconds",
                             "posture", "fall_alert", "simulated"}
        assert client.post("/api/simulate", json={"event": "fall"}).status_code == 200
        assert client.post("/api/simulate", json={"event": "inactivity"}).status_code == 200
        assert client.post("/api/simulate", json={"event": "reset"}).status_code == 200


def test_new_rules_are_seeded(tmp_path):
    with _client(tmp_path) as client:
        ids = {r["id"] for r in client.get("/api/rules").json()["rules"]}
        assert {"fall_alert", "inactivity_alert"} <= ids

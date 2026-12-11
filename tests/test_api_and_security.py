"""Integration tests for FastAPI single-port endpoints, auth, rate limiting, WS, and rules."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app


def _make_test_settings(tmp_path: Path, enable_remote_pin: bool = False) -> Settings:
    return Settings(
        enable_remote_pin=enable_remote_pin,
        remote_pin="4321",
        session_secret="test-secret-key-for-hmac",
        data_dir=tmp_path,
        db_path=tmp_path / "test.db",
        snapshot_dir=tmp_path / "snapshots",
        poll_interval_sec=0.15,
    )


def test_single_port_static_and_health(tmp_path: Path) -> None:
    app = create_app(
        settings=_make_test_settings(tmp_path, enable_remote_pin=False),
        simulation_mode=True,
        prefer_synthetic_camera=True,
    )
    with TestClient(app) as client:
        r_html = client.get("/")
        assert r_html.status_code == 200
        assert "SmartHome Hub" in r_html.text

        assert client.get("/vendor/alpine.min.js").status_code == 200
        assert client.get("/vendor/tailwind.min.js").status_code == 200

        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["hardware_mode"] == "simulation"


def test_device_validation_rejects_raw_gpio(tmp_path: Path) -> None:
    app = create_app(
        settings=_make_test_settings(tmp_path, enable_remote_pin=False),
        simulation_mode=True,
        prefer_synthetic_camera=True,
    )
    with TestClient(app) as client:
        bad = client.post("/api/devices/17", json={"state": True})
        assert bad.status_code == 422

        ok = client.post("/api/devices/living_light", json={"state": True})
        assert ok.status_code == 200
        assert ok.json()["devices"]["living_light"] is True


def test_rfid_card_roles_reach_websocket(tmp_path: Path) -> None:
    app = create_app(
        settings=_make_test_settings(tmp_path),
        simulation_mode=True,
        prefer_synthetic_camera=True,
    )
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "state_update"
        hardware = app.state.hardware
        assert hardware._process_arduino_line(
            '{"rfid_uid":"D32CB70C","access":"ADMIN_GRANTED","auth":"LOCKED"}'
        )
        assert hardware.get_devices()["door_lock"] is True
        assert hardware._process_arduino_line(
            '{"rfid_uid":"23FF7CFA","access":"GRANTED","auth":"UNLOCKED"}'
        )
        assert hardware.get_devices()["door_lock"] is False
        assert hardware._process_arduino_line(
            '{"rfid_uid":"DEADBEEF","access":"DENIED","auth":"UNLOCKED"}'
        )
        assert hardware.get_devices()["door_lock"] is False

        event_types = []
        for _ in range(8):
            message = ws.receive_json()
            if message["type"] == "security_event":
                event = message["data"]
                assert "D32CB70C" not in event["message"]
                assert "23FF7CFA" not in event["message"]
                event_types.append(event["event_type"])
                if len(event_types) == 3:
                    break
        assert event_types == ["rfid_admin_granted", "rfid_door_granted", "rfid_access_denied"]


def test_remote_pin_auth_bypass_rate_limit_and_ws(tmp_path: Path) -> None:
    app = create_app(
        settings=_make_test_settings(tmp_path, enable_remote_pin=True),
        simulation_mode=True,
        prefer_synthetic_camera=True,
    )
    with TestClient(app) as client:
        # 1. External IP is blocked from protected endpoints, /video_feed, and /ws
        ext_headers = {"X-Forwarded-For": "203.0.113.50"}
        assert client.get("/api/status", headers=ext_headers).status_code == 401
        assert client.get("/api/settings", headers=ext_headers).status_code == 401
        assert client.put("/api/demo", headers=ext_headers, json={"enabled": True}).status_code == 401
        assert client.put("/api/settings", headers=ext_headers, json={"door_unlock_seconds": 15}).status_code == 401
        assert client.get("/video_feed", headers=ext_headers).status_code == 401

        with pytest.raises(Exception):
            with client.websocket_connect("/ws", headers=ext_headers):
                pass

        # 2. Loopback local kiosk bypasses authentication
        local_headers = {"X-Forwarded-For": "127.0.0.1"}
        r_local = client.get("/api/status", headers=local_headers)
        assert r_local.status_code == 200

        # 3. Login rate limiting (5 attempts/min per IP -> 6th returns 429)
        rate_ip = {"X-Forwarded-For": "198.51.100.77"}
        for _ in range(5):
            resp = client.post("/api/login", json={"pin": "0000"}, headers=rate_ip)
            assert resp.status_code == 401
        limited = client.post("/api/login", json={"pin": "4321"}, headers=rate_ip)
        assert limited.status_code == 429

        # 4. Valid login sets HttpOnly; SameSite=Strict cookie & unlocks REST + WS
        login_ok = client.post("/api/login", json={"pin": "4321"}, headers=ext_headers)
        assert login_ok.status_code == 200
        set_cookie = login_ok.headers.get("set-cookie", "").lower()
        assert "httponly" in set_cookie
        assert "samesite=strict" in set_cookie

        assert client.get("/api/status", headers=ext_headers).status_code == 200
        with client.websocket_connect("/ws", headers=ext_headers) as ws:
            msg = ws.receive_json()
            assert msg["type"] == "state_update"
            ws.send_json({"type": "ping"})
            pong = ws.receive_json()
            assert pong["type"] == "pong"


def test_automation_rules_and_snapshot_logging(tmp_path: Path) -> None:
    app = create_app(
        settings=_make_test_settings(tmp_path, enable_remote_pin=False),
        simulation_mode=True,
        prefer_synthetic_camera=True,
    )
    with TestClient(app) as client:
        # Arm Away mode
        r_mode = client.post("/api/mode", json={"mode": "away"})
        assert r_mode.status_code == 200

        # Trigger motion & temperature spike
        client.post("/api/simulate", json={"event": "motion", "value": 4.0})
        client.post("/api/simulate", json={"event": "temp_spike", "value": 31.5})

        # Wait briefly via WS state updates until background loop runs rules
        with client.websocket_connect("/ws") as ws:
            latest = None
            for _ in range(6):
                frame = ws.receive_json()
                if frame.get("type") == "state_update":
                    latest = frame["data"]
                    if latest["alarm_active"] and latest["devices"]["fan_relay"]:
                        break
            assert latest is not None
            assert latest["alarm_active"] is True
            assert latest["devices"]["fan_relay"] is True

        events = client.get("/api/events").json()["events"]
        motion_events = [e for e in events if e["event_type"] == "motion_alert"]
        assert len(motion_events) >= 1
        snap_name = motion_events[0]["snapshot_filename"]
        assert snap_name is not None

        snap_resp = client.get(f"/api/snapshots/{snap_name}")
        assert snap_resp.status_code == 200
        assert snap_resp.headers["content-type"] == "image/jpeg"

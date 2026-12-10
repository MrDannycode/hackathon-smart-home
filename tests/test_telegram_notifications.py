"""Verify that critical rule events reach Telegram without blocking automation."""

import json
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from backend.database import Database
from backend.rules import RulesEngine


@pytest.fixture
def automation(tmp_path, monkeypatch):
    db = Database(tmp_path / "telegram.db")
    connection = MagicMock()
    response = connection.getresponse.return_value.__enter__.return_value
    response.status = 200
    response.read.return_value = b'{"ok": true}'
    connect = Mock(return_value=connection)
    monkeypatch.setattr("backend.rules.HTTPSConnection", connect)
    workers = []

    def create_worker(**kwargs):
        worker = Thread(**kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr("backend.rules.Thread", create_worker)

    def wait_for_delivery():
        for worker in workers:
            worker.join(timeout=3)
            assert not worker.is_alive()

    def create_evaluator():
        devices = dict(living_light=False, hallway_light=False, fan_relay=False, door_lock=True)
        hardware = SimpleNamespace(set_device=Mock())
        camera = SimpleNamespace(capture_snapshot=lambda prefix: f"{prefix}_snapshot.jpg")
        engine = RulesEngine(db, hardware, camera)

        def evaluate():
            return engine.evaluate(
                "away",
                dict(temperature=32, humidity=50, gas_level=400, motion_detected=True, door_open=True),
                devices,
                camera_motion=False,
            )

        return evaluate

    try:
        yield db, connect, connection, create_evaluator, wait_for_delivery
    finally:
        db.close()
        wait_for_delivery()


def test_sends_only_persisted_critical_alerts_and_respects_cooldown(automation, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100123")
    db, connect, connection, create_evaluator, wait_for_delivery = automation
    evaluate = create_evaluator()

    events = evaluate()
    assert evaluate() == []
    wait_for_delivery()

    critical = [event for event in events if event.severity == "critical"]
    assert [event.event_type for event in critical] == ["gas_alert", "motion_alert", "door_breach"]
    assert {event.event_type for event in events if event.severity == "info"} == {
        "auto_fan", "hallway_light",
    }
    assert db.list_events() == list(reversed(events))
    assert connection.request.call_count == len(critical)
    assert connect.call_count == len(critical)
    connect.assert_called_with("api.telegram.org", timeout=5.0)
    for event, request in zip(critical, connection.request.call_args_list, strict=True):
        assert request.args == ("POST", "/bot123:test-token/sendMessage")
        assert request.kwargs["headers"] == {"Content-Type": "application/json"}
        payload = json.loads(request.kwargs["body"])
        assert payload["chat_id"] == -100123
        assert payload["text"] == (
            f"SmartHome | Alertă critică #{event.id}\n"
            f"{event.message}\nMod: away\n{event.timestamp}"
        )


@pytest.mark.parametrize("configured_variable", [None, "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"])
def test_requires_both_telegram_settings(automation, monkeypatch, configured_variable):
    if configured_variable is not None:
        monkeypatch.setenv(configured_variable, "123")
    _, connect, _, create_evaluator, wait_for_delivery = automation

    assert any(event.severity == "critical" for event in create_evaluator()())
    wait_for_delivery()

    connect.assert_not_called()


def test_slow_or_failed_telegram_delivery_preserves_alarm_and_later_messages(
    automation, monkeypatch, caplog,
):
    token = "123:secret-token"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", token)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    db, _, connection, create_evaluator, wait_for_delivery = automation
    request_started = Event()
    release_request = Event()

    def request(*args, **kwargs):
        if not request_started.is_set():
            request_started.set()
            assert release_request.wait(timeout=5)
            raise TimeoutError(f"request to /bot{token}/sendMessage timed out")

    connection.request.side_effect = request
    connection.getresponse.return_value.__enter__.side_effect = [
        SimpleNamespace(status=429),
        SimpleNamespace(status=200, read=lambda _: b'{"ok": false}'),
    ]
    try:
        events = create_evaluator()()
        assert request_started.wait(timeout=3)
        assert connection.request.call_count == 1
        assert db.get_alarm_active() is True
        assert db.list_events() == list(reversed(events))
    finally:
        release_request.set()
    wait_for_delivery()

    assert connection.request.call_count == 3
    assert "Telegram delivery failed" in caplog.text
    assert "Telegram returned HTTP 429" in caplog.text
    assert "Telegram rejected event" in caplog.text
    assert token not in caplog.text

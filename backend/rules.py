"""Automation rules evaluation engine with per-rule cooldowns."""

from __future__ import annotations

import json
import logging
import os
import time
from collections import deque
from contextlib import closing
from http.client import HTTPException, HTTPSConnection
from threading import Lock, Thread
from typing import Callable
from urllib.parse import quote

from backend.database import Database
from backend.models import AutomationRule, SecurityEvent, SystemMode
from hardware.camera import CameraManager
from hardware.sensors import HardwareManager


logger = logging.getLogger(__name__)


class _TelegramNotifier:
    """Deliver critical alerts from a bounded, in-memory queue."""

    def __init__(self, token: str, chat_id: str) -> None:
        self._path = f"/bot{quote(token, safe=':')}/sendMessage"
        self._chat_id: int | str
        try:
            self._chat_id = int(chat_id)
        except ValueError:
            self._chat_id = chat_id
        self._pending: deque[SecurityEvent] = deque()
        self._lock = Lock()
        self._running = False

    def enqueue(self, event: SecurityEvent) -> None:
        with self._lock:
            if len(self._pending) >= 16:
                logger.warning("Telegram queue full for event %d", event.id)
                return
            if not self._running:
                try:
                    Thread(target=self._deliver, name="telegram-alerts", daemon=True).start()
                except RuntimeError:
                    logger.warning("Could not start Telegram delivery for event %d", event.id)
                    return
                self._running = True
            self._pending.append(event)

    def _deliver(self) -> None:
        while True:
            with self._lock:
                if not self._pending:
                    self._running = False
                    return
                event = self._pending.popleft()

            body = json.dumps({
                "chat_id": self._chat_id,
                "text": (
                    f"SmartHome | Alertă critică #{event.id}\n"
                    f"{event.message}\nMod: {event.mode_at_event}\n{event.timestamp}"
                ),
            }).encode("utf-8")
            try:
                with closing(HTTPSConnection("api.telegram.org", timeout=5.0)) as connection:
                    connection.request(
                        "POST", self._path, body=body, headers={"Content-Type": "application/json"},
                    )
                    with connection.getresponse() as response:
                        if response.status != 200:
                            logger.warning(
                                "Telegram returned HTTP %d for event %d", response.status, event.id,
                            )
                        else:
                            reply = json.loads(response.read(64 * 1024))
                            if not isinstance(reply, dict) or reply.get("ok") is not True:
                                logger.warning("Telegram rejected event %d", event.id)
            except (OSError, HTTPException, ValueError):
                # HTTP exception text can include the token-bearing request path.
                logger.warning("Telegram delivery failed for event %d", event.id)


class RulesEngine:
    """Evaluates sensor readings against persisted rules and system mode."""

    def __init__(self, db: Database, hardware: HardwareManager, camera: CameraManager) -> None:
        self._db = db
        self._hardware = hardware
        self._camera = camera
        self._cooldowns: dict[str, float] = {}
        self._hallway_idle_seconds = 0.0
        self._hallway_last_tick: float | None = None
        self._hallway_inputs_available = False
        self._hallway_was_on = False
        self._hallway_suppressed_until = 0.0
        self._gas_ventilation_active = False
        self._gas_below_since: float | None = None
        self._temperature_fan_requested = False
        self._inactivity_sim_until = 0.0
        self._last_activity_at = time.monotonic()
        token = os.getenv("TELEGRAM_BOT_TOKEN", "9252283784:AAFrnzQyKX6AU2B55ETtLs_2STIpIh29_m4").strip()
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "7761843557").strip()
        self._telegram = _TelegramNotifier(token, chat_id) if token and chat_id else None
        if self._telegram is None:
            missing = [name for name, value in (("TELEGRAM_BOT_TOKEN", token), ("TELEGRAM_CHAT_ID", chat_id)) if not value]
            logger.warning("Telegram alerts disabled: %s not set in the environment", ", ".join(missing))
        else:
            logger.info("Telegram alerts enabled for critical events")

    def manual_hallway_control(self, state: bool) -> None:
        now = time.monotonic()
        self._hallway_idle_seconds = 0.0
        self._hallway_last_tick = now
        self._hallway_was_on = state
        self._hallway_suppressed_until = (
            0.0 if state else now + self._db.get_effective_automation_settings().hallway_manual_off_seconds
        )

    def _evaluate_hallway(
        self, mode: SystemMode, devices: dict[str, bool], motion: bool,
        inputs_available: bool, rules: dict[str, AutomationRule], source: str,
    ) -> SecurityEvent | None:
        now = time.monotonic()
        dt = max(0.0, now - self._hallway_last_tick) if self._hallway_last_tick is not None else 0.0
        self._hallway_last_tick = now
        if inputs_available and self._hallway_inputs_available and devices["hallway_light"]:
            self._hallway_idle_seconds += dt
        self._hallway_inputs_available = inputs_available
        if devices["hallway_light"] and not self._hallway_was_on:
            self._hallway_idle_seconds = 0.0
        settings = self._db.get_effective_automation_settings()
        if self._db.get_demo_mode():
            self._hallway_suppressed_until = 0.0
        timeout = getattr(settings, f"hallway_{mode}_seconds")
        rule = rules.get("night_hallway_motion")
        enabled = mode != "night" or (rule is not None and rule.enabled)
        event = None
        if motion:
            self._hallway_idle_seconds = 0.0
            if enabled and now >= self._hallway_suppressed_until and not devices["hallway_light"]:
                self._hardware.set_device("hallway_light", True)
                devices["hallway_light"] = True
                event = self._db.add_event(
                    event_type="night_light" if mode == "night" else "hallway_light",
                    severity="info", message=f"Lumina din hol aprinsă de {source}", mode_at_event=mode,
                )
        elif inputs_available and devices["hallway_light"] and self._hallway_idle_seconds >= timeout:
            self._hardware.set_device("hallway_light", False)
            devices["hallway_light"] = False
        self._hallway_was_on = devices["hallway_light"]
        return event

    def simulate_inactivity(self, duration_sec: float = 90.0) -> None:
        """Demo: behave as if nobody moved for a long time."""
        now = time.monotonic()
        self._inactivity_sim_until = now + duration_sec
        self._cooldowns.pop("inactivity_alert", None)
        self._cooldowns.pop("inactivity_critical", None)

    def reset_simulation(self) -> None:
        self._inactivity_sim_until = 0.0
        self._last_activity_at = time.monotonic()
        self._cooldowns.pop("fall_alert", None)

    def notify_event(self, event: SecurityEvent) -> None:
        """Forward a critical event created outside evaluate() (e.g. SOS) to Telegram."""
        if self._telegram is not None and event.severity == "critical":
            self._telegram.enqueue(event)

    def _evaluate_inactivity(
        self, mode: SystemMode, any_motion: bool, motion_inputs_available: bool,
        camera_meta: dict | None, rules: dict[str, AutomationRule],
    ) -> SecurityEvent | None:
        now = time.monotonic()
        simulated = now < self._inactivity_sim_until
        if any_motion and not simulated:
            self._last_activity_at = now
        rule = rules.get("inactivity_alert")
        if not rule or not rule.enabled or mode == "away":
            return None
        if not simulated and not motion_inputs_available:
            return None
        idle = now - self._last_activity_at
        if simulated:
            idle = max(idle, 1e6)
        demo = self._db.get_demo_mode()
        minutes = rule.threshold if rule.threshold is not None else 30.0
        limit = 20.0 if demo else max(60.0, minutes * 60.0)
        if idle < limit:
            return None
        critical = idle >= 2 * limit
        key = "inactivity_critical" if critical else "inactivity_alert"
        if not self._ready(key, 60.0 if demo else 600.0):
            return None
        shown = int(idle // 60) if idle < 1e5 else int(limit // 60) or 1
        if critical:
            self._db.set_alarm_active(True)
        return self._db.add_event(
            event_type="inactivity_alert",
            severity="critical" if critical else "warning",
            message=(
                f"Nicio mișcare observată de {shown} min"
                if limit >= 60 else f"Nicio mișcare observată de {int(min(idle, limit))} s"
            ),
            mode_at_event=mode,
        )

    def _ready(self, key: str, cooldown_sec: float, now_fn: Callable[[], float] = time.monotonic) -> bool:
        now = now_fn()
        last = self._cooldowns.get(key, -1e9)
        if (now - last) >= cooldown_sec:
            self._cooldowns[key] = now
            return True
        return False

    def evaluate(
        self,
        mode: SystemMode,
        sensors: dict[str, float | bool | None],
        devices: dict[str, bool],
        camera_motion: bool,
        motion_inputs_available: bool = True,
        camera_meta: dict | None = None,
    ) -> list[SecurityEvent]:
        """Evaluate all enabled automation rules and return any newly created events."""
        rules_by_id = {r.id: r for r in self._db.list_rules()}
        created_events: list[SecurityEvent] = []

        temp = sensors["temperature"]
        gas = sensors["gas_level"]
        pir_motion = bool(sensors["motion_detected"])
        door_open = bool(sensors["door_open"])
        any_motion = pir_motion or camera_motion
        motion_source = "PIR + cameră" if pir_motion and camera_motion else ("PIR" if pir_motion else "cameră")

        # 1. Auto Fan on High Temperature
        fan_rule = rules_by_id.get("auto_fan_high_temp")
        if not fan_rule or not fan_rule.enabled:
            self._temperature_fan_requested = False
        if fan_rule and fan_rule.enabled:
            threshold = fan_rule.threshold if fan_rule.threshold is not None else 28.0
            if temp is not None:
                self._temperature_fan_requested = temp > threshold
            if temp is not None and temp > threshold and not devices["fan_relay"]:
                self._hardware.set_device("fan_relay", True)
                devices["fan_relay"] = True
                if self._ready("auto_fan_high_temp", 30.0):
                    created_events.append(
                        self._db.add_event(
                            event_type="auto_fan",
                            severity="info",
                            message=f"Auto-enabled fan relay: temperature {temp:.1f}°C > {threshold:.1f}°C",
                            mode_at_event=mode,
                        )
                    )

        # 2. Gas Leak / Poor Air Quality Alert
        gas_rule = rules_by_id.get("gas_leak_alert")
        if gas_rule and gas_rule.enabled:
            threshold = gas_rule.threshold if gas_rule.threshold is not None else 300.0
            if gas is not None and gas > threshold:
                self._gas_ventilation_active = True
                self._gas_below_since = None
                self._db.set_alarm_active(True)
                if not devices["fan_relay"]:
                    self._hardware.set_device("fan_relay", True)
                    devices["fan_relay"] = True
                if self._ready("gas_leak_alert", 20.0):
                    snap = self._camera.capture_snapshot("gas")
                    created_events.append(
                        self._db.add_event(
                            event_type="gas_alert",
                            severity="critical",
                            message=f"Gas/smoke threshold exceeded ({gas:.0f} ppm > {threshold:.0f} ppm)",
                            mode_at_event=mode,
                            snapshot_filename=snap,
                        )
                    )
            elif gas is not None and gas < threshold and self._gas_ventilation_active:
                now = time.monotonic()
                if self._gas_below_since is None:
                    self._gas_below_since = now
                delay = self._db.get_effective_automation_settings().gas_fan_off_seconds
                if now - self._gas_below_since >= delay and not self._temperature_fan_requested:
                    if devices["fan_relay"]:
                        self._hardware.set_device("fan_relay", False)
                        devices["fan_relay"] = False
                        created_events.append(self._db.add_event(
                            event_type="auto_fan_off", severity="info", mode_at_event=mode,
                            message=f"Ventilator oprit: nivelul de gaz este sub prag de {delay} secunde",
                        ))
                    self._gas_ventilation_active = False
                    self._gas_below_since = None
            else:
                # Missing readings or equality with the limit do not establish
                # a continuous recovery period below the configured threshold.
                self._gas_below_since = None
        else:
            self._gas_below_since = None
            self._gas_ventilation_active = False

        # 3. Away Mode Motion Security Alert
        motion_rule = rules_by_id.get("away_motion_alarm")
        if motion_rule and motion_rule.enabled and mode == "away" and any_motion:
            self._db.set_alarm_active(True)
            if self._ready("away_motion_alarm", 15.0):
                source = "PIR & Camera" if (pir_motion and camera_motion) else ("Camera" if camera_motion else "PIR")
                snap = self._camera.capture_snapshot("motion")
                created_events.append(
                    self._db.add_event(
                        event_type="motion_alert",
                        severity="critical",
                        message=f"Security alert: {source} motion detected in Away mode",
                        mode_at_event=mode,
                        snapshot_filename=snap,
                    )
                )

        # 4. Away Mode Door Breach Alert
        door_rule = rules_by_id.get("away_door_alarm")
        if door_rule and door_rule.enabled and mode == "away" and door_open:
            self._db.set_alarm_active(True)
            if self._ready("away_door_alarm", 15.0):
                snap = self._camera.capture_snapshot("door")
                created_events.append(
                    self._db.add_event(
                        event_type="door_breach",
                        severity="critical",
                        message="Security alert: Entry door opened while in Away mode",
                        mode_at_event=mode,
                        snapshot_filename=snap,
                    )
                )

        event = self._evaluate_hallway(mode, devices, any_motion, motion_inputs_available, rules_by_id, motion_source)
        if event is not None:
            created_events.append(event)

        # 6. Fall detection (anonymous camera metadata, no snapshot on purpose)
        fall_rule = rules_by_id.get("fall_alert")
        if fall_rule and fall_rule.enabled and camera_meta and camera_meta.get("fall_alert"):
            self._db.set_alarm_active(True)
            if self._ready("fall_alert", 60.0):
                created_events.append(
                    self._db.add_event(
                        event_type="fall_alert",
                        severity="critical",
                        message="Posibilă cădere detectată: persoana este întinsă și nu se mișcă",
                        mode_at_event=mode,
                    )
                )

        # 7. Prolonged inactivity at home
        cam_activity = bool(camera_meta and camera_meta.get("motion_level", 0.0) > 0.02)
        event = self._evaluate_inactivity(
            mode, any_motion or cam_activity, motion_inputs_available, camera_meta, rules_by_id,
        )
        if event is not None:
            created_events.append(event)

        if self._telegram is not None:
            for event in created_events:
                if event.severity == "critical":
                    self._telegram.enqueue(event)

        return created_events

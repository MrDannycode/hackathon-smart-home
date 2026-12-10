"""Automation rules evaluation engine with per-rule cooldowns."""

from __future__ import annotations

import time
from typing import Callable

from backend.database import Database
from backend.models import AutomationRule, SecurityEvent, SystemMode
from hardware.camera import CameraManager
from hardware.sensors import HardwareManager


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

        return created_events

"""Automation rules evaluation engine with per-rule cooldowns."""

from __future__ import annotations

import time
from typing import Callable

from backend.database import Database
from backend.models import SecurityEvent, SystemMode
from hardware.camera import CameraManager
from hardware.sensors import HardwareManager


class RulesEngine:
    """Evaluates sensor readings against persisted rules and system mode."""

    def __init__(self, db: Database, hardware: HardwareManager, camera: CameraManager) -> None:
        self._db = db
        self._hardware = hardware
        self._camera = camera
        self._cooldowns: dict[str, float] = {}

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
        sensors: dict[str, float | bool],
        devices: dict[str, bool],
        camera_motion: bool,
    ) -> list[SecurityEvent]:
        """Evaluate all enabled automation rules and return any newly created events."""
        rules_by_id = {r.id: r for r in self._db.list_rules()}
        created_events: list[SecurityEvent] = []

        temp = float(sensors["temperature"])
        gas = float(sensors["gas_level"])
        pir_motion = bool(sensors["motion_detected"])
        door_open = bool(sensors["door_open"])
        any_motion = pir_motion or camera_motion

        # 1. Auto Fan on High Temperature
        fan_rule = rules_by_id.get("auto_fan_high_temp")
        if fan_rule and fan_rule.enabled:
            threshold = fan_rule.threshold if fan_rule.threshold is not None else 28.0
            if temp > threshold and not devices["fan_relay"]:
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
            if gas > threshold:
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

        # 5. Night Mode Pathway Light
        night_rule = rules_by_id.get("night_hallway_motion")
        if night_rule and night_rule.enabled and mode == "night" and any_motion:
            if not devices["hallway_light"]:
                self._hardware.set_device("hallway_light", True)
                devices["hallway_light"] = True
                if self._ready("night_hallway_motion", 15.0):
                    created_events.append(
                        self._db.add_event(
                            event_type="night_light",
                            severity="info",
                            message="Turned on hallway light on night-time motion",
                            mode_at_event=mode,
                        )
                    )

        return created_events

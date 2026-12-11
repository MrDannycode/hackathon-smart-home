"""Pydantic v2 models defining the shared REST & WebSocket data contract."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SystemMode = Literal["home", "away", "night"]
DeviceId = Literal[
    "living_light", "hallway_light", "kitchen_light", "bedroom_light",
    "front_light", "garden_light", "fan_relay", "door_lock",
]
EventSeverity = Literal["info", "warning", "critical"]
SimulationEventType = Literal["motion", "door", "temp_spike", "gas_spike", "fall", "inactivity", "card", "reset"]


class SensorReadings(BaseModel):
    temperature: float | None
    humidity: float | None
    gas_level: float | None
    motion_detected: bool | None
    door_open: bool | None


class SensorConnection(BaseModel):
    source: Literal["arduino", "gpio", "unavailable"]
    connected: bool
    telemetry_age_seconds: float | None
    sensor_age_seconds: dict[str, float | None]


class DeviceStates(BaseModel):
    living_light: bool
    hallway_light: bool
    kitchen_light: bool = False
    bedroom_light: bool = False
    front_light: bool = False
    garden_light: bool = False
    fan_relay: bool
    door_lock: bool


class AutomationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hallway_home_seconds: int = Field(default=60, ge=1, le=3600, strict=True)
    hallway_night_seconds: int = Field(default=30, ge=1, le=3600, strict=True)
    hallway_away_seconds: int = Field(default=30, ge=1, le=3600, strict=True)
    hallway_manual_off_seconds: int = Field(default=30, ge=0, le=3600, strict=True)
    door_unlock_seconds: int = Field(default=10, ge=1, le=120, strict=True)
    gas_fan_off_seconds: int = Field(default=8, ge=1, le=3600, strict=True)

    def effective(self, demo_mode: bool) -> AutomationSettings:
        if not demo_mode:
            return self
        return AutomationSettings(
            hallway_home_seconds=10, hallway_night_seconds=5, hallway_away_seconds=5,
            hallway_manual_off_seconds=0, door_unlock_seconds=5,
            gas_fan_off_seconds=self.gas_fan_off_seconds,
        )


class DemoModeRequest(BaseModel):
    enabled: bool = Field(strict=True)


class AutomationRule(BaseModel):
    id: str
    name: str
    description: str
    enabled: bool
    threshold: float | None = None
    unit: str | None = None


class SecurityEvent(BaseModel):
    id: int
    timestamp: str
    event_type: str
    severity: EventSeverity
    message: str
    snapshot_filename: str | None = None
    mode_at_event: SystemMode
    acknowledged: bool = False


class CameraMeta(BaseModel):
    """Anonymous activity metadata derived in RAM from the camera. No image data."""

    person_detected: bool = False
    motion_level: float = 0.0
    inactivity_seconds: float = 0.0
    posture: Literal["none", "upright", "bent", "lying"] = "none"
    fall_alert: bool = False
    simulated: bool = False


class SystemSnapshot(BaseModel):
    timestamp: str
    mode: SystemMode
    alarm_active: bool
    hardware_mode: Literal["simulation", "raspberry_pi"]
    camera_backend: str
    sensors: SensorReadings
    sensor_connection: SensorConnection
    devices: DeviceStates
    rules: list[AutomationRule]
    recent_events: list[SecurityEvent]
    automation_settings: AutomationSettings = Field(default_factory=AutomationSettings)
    camera_meta: CameraMeta | None = None
    door_unlock_seconds_applied: int | None = None
    demo_mode: bool = False
    effective_automation_settings: AutomationSettings = Field(default_factory=AutomationSettings)
    # Kiosk sleep screen opens only with an authorized RFID card (or the PIN fallback).
    kiosk_card_lock: bool = False
    kiosk_auto_sleep_seconds: int = 0
    # True while the physical alarm lamp is commanded to blink.
    alarm_lamp: bool = False


class LoginRequest(BaseModel):
    pin: str = Field(..., pattern=r"^\d{4}$", description="4-digit numeric PIN")


class ModeUpdateRequest(BaseModel):
    mode: SystemMode


class DeviceToggleRequest(BaseModel):
    state: bool


class RuleUpdateRequest(BaseModel):
    enabled: bool
    threshold: float | None = Field(default=None, ge=0.0, le=2000.0)


class AudioTestRequest(BaseModel):
    sound: Literal["siren", "chime", "denied", "ok", "speech"] = "ok"


class SimulateEventRequest(BaseModel):
    event: SimulationEventType
    value: float | bool | None = None

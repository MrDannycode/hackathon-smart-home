"""Pydantic v2 models defining the shared REST & WebSocket data contract."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

SystemMode = Literal["home", "away", "night"]
DeviceId = Literal["living_light", "hallway_light", "fan_relay", "door_lock"]
EventSeverity = Literal["info", "warning", "critical"]
SimulationEventType = Literal["motion", "door", "temp_spike", "gas_spike", "reset"]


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
    fan_relay: bool
    door_lock: bool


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


class LoginRequest(BaseModel):
    pin: str = Field(..., pattern=r"^\d{4}$", description="4-digit numeric PIN")


class ModeUpdateRequest(BaseModel):
    mode: SystemMode


class DeviceToggleRequest(BaseModel):
    state: bool


class RuleUpdateRequest(BaseModel):
    enabled: bool
    threshold: float | None = Field(default=None, ge=0.0, le=2000.0)


class SimulateEventRequest(BaseModel):
    event: SimulationEventType
    value: float | bool | None = None

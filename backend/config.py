"""Central configuration for the Smart Home server."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from defaults and environment variables."""

    host: str = field(default_factory=lambda: os.getenv("HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: int(os.getenv("PORT", "8000")))

    # Remote security settings
    enable_remote_pin: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("ENABLE_REMOTE_PIN"), False)
    )
    remote_pin: str = field(default_factory=lambda: os.getenv("REMOTE_PIN", "1234"))
    session_secret: str = field(
        default_factory=lambda: os.getenv("SESSION_SECRET") or secrets.token_hex(32)
    )
    # Kiosk sleep screen: wake only with an authorized RFID card (PIN as fallback).
    kiosk_card_lock: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("KIOSK_CARD_LOCK"), True)
    )
    # Card-locked kiosk goes back to sleep after this many idle seconds (0 = never).
    kiosk_auto_sleep_seconds: int = field(
        default_factory=lambda: max(0, int(os.getenv("KIOSK_AUTO_SLEEP_SECONDS", "120")))
    )
    # Audio notifications (Bluetooth speaker on the Pi). See docs/AUDIO_SETUP.md.
    audio_enabled: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("AUDIO_ENABLED"), True)
    )
    audio_volume: int = field(
        default_factory=lambda: max(0, min(100, int(os.getenv("AUDIO_VOLUME", "80"))))
    )
    # Optional PulseAudio/PipeWire sink name; empty = system default output.
    audio_sink: str = field(default_factory=lambda: os.getenv("AUDIO_SINK", ""))
    # Optional speaker MAC (AA:BB:CC:DD:EE:FF): reconnected automatically if it sleeps.
    audio_bt_mac: str = field(default_factory=lambda: os.getenv("AUDIO_BT_MAC", ""))
    session_ttl_seconds: int = 12 * 3600
    login_max_attempts_per_min: int = 5

    # Storage paths
    data_dir: Path = field(
        default_factory=lambda: Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
    )
    db_path: Path = field(
        default_factory=lambda: Path(
            os.getenv("DB_PATH", str(BASE_DIR / "data" / "smarthome.db"))
        )
    )
    snapshot_dir: Path = field(
        default_factory=lambda: Path(
            os.getenv("SNAPSHOT_DIR", str(BASE_DIR / "data" / "snapshots"))
        )
    )
    frontend_dir: Path = field(default_factory=lambda: BASE_DIR / "frontend")

    # Loop & Automation defaults
    poll_interval_sec: float = 1.0
    temp_fan_threshold: float = 28.0
    gas_alert_threshold: float = 300.0


def get_settings() -> Settings:
    """Create a fresh Settings instance (useful for tests with env overrides)."""
    return Settings()

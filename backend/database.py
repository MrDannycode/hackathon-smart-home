"""SQLite persistence layer for security events, rules, and system state."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from backend.models import AutomationRule, AutomationSettings, EventSeverity, SecurityEvent, SystemMode

DEFAULT_RULES: tuple[dict[str, object], ...] = (
    {
        "id": "auto_fan_high_temp",
        "name": "Auto Ventilation Fan",
        "description": "Turn on fan relay automatically when temperature exceeds threshold",
        "enabled": True,
        "threshold": 28.0,
        "unit": "°C",
    },
    {
        "id": "away_motion_alarm",
        "name": "Away Motion Guard",
        "description": "Trigger alarm and capture camera snapshot on motion in Away mode",
        "enabled": True,
        "threshold": None,
        "unit": None,
    },
    {
        "id": "away_door_alarm",
        "name": "Away Door Breach",
        "description": "Trigger alarm and capture snapshot if door opens in Away mode",
        "enabled": True,
        "threshold": None,
        "unit": None,
    },
    {
        "id": "gas_leak_alert",
        "name": "Air Quality / Gas Alert",
        "description": "Activate fan and trigger critical alert when gas exceeds threshold",
        "enabled": True,
        "threshold": 300.0,
        "unit": "ppm",
    },
    {
        "id": "night_hallway_motion",
        "name": "Night Pathway Light",
        "description": "Turn on hallway light automatically when motion is detected at night",
        "enabled": True,
        "threshold": None,
        "unit": None,
    },
    {
        "id": "fall_alert",
        "name": "Detecție cădere",
        "description": "Critical alert when the camera sees a person fall and stay on the floor (no images stored)",
        "enabled": True,
        "threshold": None,
        "unit": None,
    },
    {
        "id": "inactivity_alert",
        "name": "Alertă inactivitate",
        "description": "Warn when no movement is seen at home for longer than the threshold",
        "enabled": True,
        "threshold": 30.0,
        "unit": "min",
    },
)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Database:
    """Thread-safe SQLite repository."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self._db_path), check_same_thread=False, timeout=10.0
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS system_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS automation_rules (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    enabled INTEGER NOT NULL,
                    threshold REAL,
                    unit TEXT
                );

                CREATE TABLE IF NOT EXISTS security_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    message TEXT NOT NULL,
                    snapshot_filename TEXT,
                    mode_at_event TEXT NOT NULL,
                    acknowledged INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO system_state (key, value) VALUES ('mode', 'home')"
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO system_state (key, value) VALUES ('alarm_active', '0')"
            )
            for rule in DEFAULT_RULES:
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO automation_rules
                        (id, name, description, enabled, threshold, unit)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rule["id"],
                        rule["name"],
                        rule["description"],
                        1 if rule["enabled"] else 0,
                        rule["threshold"],
                        rule["unit"],
                    ),
                )
            self._conn.commit()

    def get_mode(self) -> SystemMode:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM system_state WHERE key = 'mode'"
            ).fetchone()
            val = row["value"] if row else "home"
            return val if val in {"home", "away", "night"} else "home"  # type: ignore[return-value]

    def get_automation_settings(self) -> AutomationSettings:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM system_state WHERE key = 'automation_settings'"
            ).fetchone()
            return AutomationSettings.model_validate_json(row["value"]) if row else AutomationSettings()

    def set_automation_settings(self, settings: AutomationSettings) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO system_state (key, value) VALUES ('automation_settings', ?)",
                (settings.model_dump_json(),),
            )
            self._conn.commit()

    def get_demo_mode(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT value FROM system_state WHERE key = 'demo_mode'").fetchone()
            return bool(row and row["value"] == "1")

    def set_demo_mode(self, enabled: bool) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO system_state (key, value) VALUES ('demo_mode', ?)",
                ("1" if enabled else "0",),
            )
            self._conn.commit()

    def get_effective_automation_settings(self) -> AutomationSettings:
        with self._lock:
            return self.get_automation_settings().effective(self.get_demo_mode())

    def set_mode(self, mode: SystemMode) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO system_state (key, value) VALUES ('mode', ?)",
                (mode,),
            )
            self._conn.commit()

    def get_alarm_active(self) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM system_state WHERE key = 'alarm_active'"
            ).fetchone()
            return bool(row and row["value"] == "1")

    def set_alarm_active(self, active: bool) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO system_state (key, value) VALUES ('alarm_active', ?)",
                ("1" if active else "0",),
            )
            self._conn.commit()

    def list_rules(self) -> list[AutomationRule]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, description, enabled, threshold, unit FROM automation_rules ORDER BY rowid"
            ).fetchall()
            return [
                AutomationRule(
                    id=r["id"],
                    name=r["name"],
                    description=r["description"],
                    enabled=bool(r["enabled"]),
                    threshold=r["threshold"],
                    unit=r["unit"],
                )
                for r in rows
            ]

    def update_rule(
        self, rule_id: str, enabled: bool, threshold: float | None = None
    ) -> AutomationRule | None:
        with self._lock:
            existing = self._conn.execute(
                "SELECT id, name, description, enabled, threshold, unit FROM automation_rules WHERE id = ?",
                (rule_id,),
            ).fetchone()
            if existing is None:
                return None

            new_threshold = (
                threshold if threshold is not None else existing["threshold"]
            )
            self._conn.execute(
                "UPDATE automation_rules SET enabled = ?, threshold = ? WHERE id = ?",
                (1 if enabled else 0, new_threshold, rule_id),
            )
            self._conn.commit()
            return AutomationRule(
                id=existing["id"],
                name=existing["name"],
                description=existing["description"],
                enabled=enabled,
                threshold=new_threshold,
                unit=existing["unit"],
            )

    def add_event(
        self,
        event_type: str,
        severity: EventSeverity,
        message: str,
        mode_at_event: SystemMode,
        snapshot_filename: str | None = None,
    ) -> SecurityEvent:
        ts = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO security_events
                    (timestamp, event_type, severity, message, snapshot_filename, mode_at_event, acknowledged)
                VALUES (?, ?, ?, ?, ?, ?, 0)
                """,
                (ts, event_type, severity, message, snapshot_filename, mode_at_event),
            )
            self._conn.commit()
            event_id = int(cur.lastrowid or 0)
            return SecurityEvent(
                id=event_id,
                timestamp=ts,
                event_type=event_type,
                severity=severity,
                message=message,
                snapshot_filename=snapshot_filename,
                mode_at_event=mode_at_event,
                acknowledged=False,
            )

    def list_events(self, limit: int = 50) -> list[SecurityEvent]:
        capped = max(1, min(200, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, timestamp, event_type, severity, message, snapshot_filename, mode_at_event, acknowledged
                FROM security_events
                ORDER BY id DESC
                LIMIT ?
                """,
                (capped,),
            ).fetchall()
            return [
                SecurityEvent(
                    id=int(r["id"]),
                    timestamp=r["timestamp"],
                    event_type=r["event_type"],
                    severity=r["severity"],
                    message=r["message"],
                    snapshot_filename=r["snapshot_filename"],
                    mode_at_event=r["mode_at_event"],
                    acknowledged=bool(r["acknowledged"]),
                )
                for r in rows
            ]

    def ack_all_events(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE security_events SET acknowledged = 1 WHERE acknowledged = 0"
            )
            self._conn.commit()
            return int(cur.rowcount)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

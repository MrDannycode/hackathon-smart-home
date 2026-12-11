"""Single-port FastAPI server for the Smart Home prototype.

Serves REST (/api/...), WebSocket (/ws), MJPEG camera stream (/video_feed),
security snapshots (/api/snapshots/{filename}), and zero-build frontend (/).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend.auth import (
    LoginRateLimiter,
    clear_session_cookie,
    get_client_ip,
    is_connection_authenticated,
    is_local_ip,
    require_auth,
    set_session_cookie,
    verify_pin,
)
from backend.config import Settings, get_settings
from backend.database import Database, utc_now_iso
from backend.models import (
    AudioTestRequest,
    AutomationSettings,
    CameraMeta,
    DemoModeRequest,
    AutomationRule,
    DeviceId,
    DeviceStates,
    DeviceToggleRequest,
    EventSeverity,
    LoginRequest,
    ModeUpdateRequest,
    RuleUpdateRequest,
    SensorReadings,
    SimulateEventRequest,
    SystemSnapshot,
)
from backend.rules import RulesEngine
from backend.ws_manager import WebSocketManager
from hardware.audio import AudioManager
from hardware.camera import CameraManager
from hardware.sensors import HardwareManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

RFID_EVENTS: dict[str, tuple[str, EventSeverity, str]] = {
    "admin": ("rfid_admin_granted", "info", "Acces Admin autorizat prin RFID"),
    "door": ("rfid_door_granted", "info", "Acces la ușă autorizat prin RFID"),
    "denied": ("rfid_access_denied", "warning", "Cartelă RFID neautorizată"),
}


def build_snapshot(app: FastAPI) -> SystemSnapshot:
    """Assemble the canonical SystemSnapshot payload from current hardware + DB state."""
    hardware: HardwareManager = app.state.hardware
    camera: CameraManager = app.state.camera
    db: Database = app.state.db

    sensors_raw, sensor_connection = hardware.get_real_sensor_state()
    devices_raw = hardware.get_devices()

    return SystemSnapshot(
        timestamp=utc_now_iso(),
        mode=db.get_mode(),
        alarm_active=db.get_alarm_active(),
        hardware_mode="simulation" if hardware.is_simulation else "raspberry_pi",
        camera_backend=camera.backend_name,
        sensors=SensorReadings(**sensors_raw),
        sensor_connection=sensor_connection,
        camera_meta=CameraMeta(**camera.get_activity()),
        devices=DeviceStates(**devices_raw),
        rules=db.list_rules(),
        recent_events=db.list_events(limit=25),
        automation_settings=db.get_automation_settings(),
        demo_mode=db.get_demo_mode(),
        effective_automation_settings=db.get_effective_automation_settings(),
        kiosk_card_lock=app.state.settings.kiosk_card_lock,
        kiosk_auto_sleep_seconds=app.state.settings.kiosk_auto_sleep_seconds,
        alarm_lamp=hardware.alarm_lamp_active,
        door_unlock_seconds_applied=(
            None if sensor_connection["source"] == "arduino" and not sensor_connection["connected"]
            else hardware.door_unlock_seconds_applied
        ),
    )


async def broadcast_state(app: FastAPI) -> None:
    """Broadcast current SystemSnapshot to all connected WebSocket clients."""
    ws_manager: WebSocketManager = app.state.ws_manager
    # Every alarm change ends with a broadcast, so keep the lamp in step here.
    alarm_active = app.state.db.get_alarm_active()
    app.state.hardware.set_alarm_lamp(alarm_active)
    audio: AudioManager = app.state.audio
    audio.set_alarm(alarm_active)
    announce_door_change(app)
    snapshot = build_snapshot(app)
    await ws_manager.broadcast(
        {"type": "state_update", "data": snapshot.model_dump()}
    )


def announce_door_change(app: FastAPI) -> None:
    """Speaker feedback for the lock (card, app button, auto-relock)."""
    locked = app.state.hardware.get_devices().get("door_lock")
    previous = getattr(app.state, "door_locked_prev", None)
    app.state.door_locked_prev = locked
    if previous is None or previous == locked:
        return
    if locked:
        app.state.audio.announce("ok", "Ușa a fost încuiată.")
    else:
        app.state.audio.announce("chime", "Ușa a fost descuiată.")


def _mask_uid(uid: str) -> str:
    uid = str(uid or "")
    return f"…{uid[-4:]}" if len(uid) > 4 else uid


async def process_card_scans(app: FastAPI) -> None:
    """Log RFID scans and tell clients, so the kiosk can wake on a valid card."""
    hardware: HardwareManager = app.state.hardware
    db: Database = app.state.db
    ws_manager: WebSocketManager = app.state.ws_manager
    for scan in hardware.consume_card_scans():
        granted = bool(scan.get("granted"))
        uid = _mask_uid(scan.get("uid", ""))
        ev = db.add_event(
            event_type="rfid_granted" if granted else "rfid_denied",
            severity="info" if granted else "warning",
            message=(
                f"Card RFID autorizat ({uid}) - acces permis"
                if granted
                else f"Card RFID neautorizat ({uid}) - acces refuzat"
            ),
            mode_at_event=db.get_mode(),
        )
        if not granted:
            app.state.audio.announce("denied", "Card neautorizat.")
        await ws_manager.broadcast({"type": "rfid_scan", "data": {"granted": granted, "event_id": ev.id}})
        await ws_manager.broadcast(
            {"type": "security_event", "data": ev.model_dump(), "alarm_active": db.get_alarm_active()}
        )


async def sensor_automation_loop(app: FastAPI) -> None:
    """Background 1Hz loop polling sensors, running automation rules, and pushing WS updates."""
    settings: Settings = app.state.settings
    hardware: HardwareManager = app.state.hardware
    camera: CameraManager = app.state.camera
    db: Database = app.state.db
    rules_engine: RulesEngine = app.state.rules_engine
    ws_manager: WebSocketManager = app.state.ws_manager

    while True:
        try:
            if hardware.is_simulation:
                sensors = hardware.read_sensors()
                cam_motion = camera.check_motion()
                motion_inputs_available = True
            else:
                sensors, connection = hardware.get_real_sensor_state()
                gas_age = connection["sensor_age_seconds"]["gas_level"]
                if gas_age is None or gas_age >= 2.0:
                    sensors["gas_level"] = None
                age = connection["sensor_age_seconds"]["motion_detected"]
                pir_available = age is not None and age < 2.0 and sensors["motion_detected"] is not None
                pir_event = hardware.consume_pir_motion()
                cam_available, cam_motion = camera.get_real_motion()
                if not pir_available:
                    sensors["motion_detected"] = None
                elif pir_event:
                    sensors["motion_detected"] = True
                pir_expected = connection["source"] != "unavailable"
                motion_inputs_available = (
                    (pir_available or cam_available) and (not pir_expected or pir_available)
                    and (not camera.has_physical_camera or cam_available)
                )
                # Let the Arduino finish booting and start sending telemetry before writing.
                if connection["source"] != "arduino" or connection["connected"]:
                    hardware.configure_door_timeout(db.get_effective_automation_settings().door_unlock_seconds)
            devices = hardware.get_devices()
            mode = db.get_mode()

            new_events = rules_engine.evaluate(
                mode=mode,
                sensors=sensors,
                devices=devices,
                camera_motion=cam_motion,
                motion_inputs_available=motion_inputs_available,
                camera_meta=camera.get_activity(),
            )
            for access in hardware.consume_rfid_access_events():
                event_type, severity, message = RFID_EVENTS[access]
                new_events.append(db.add_event(event_type, severity, message, mode))

            await process_card_scans(app)

            alarm_active = db.get_alarm_active()
            for ev in new_events:
                await ws_manager.broadcast(
                    {
                        "type": "security_event",
                        "data": ev.model_dump(),
                        "alarm_active": alarm_active,
                    }
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Error in sensor_automation_loop: %s", exc)

        try:
            await broadcast_state(app)
        except Exception as exc:
            logger.exception("Error broadcasting periodic system state: %s", exc)

        await asyncio.sleep(settings.poll_interval_sec)


def create_app(
    settings: Settings | None = None,
    simulation_mode: bool | None = None,
    prefer_synthetic_camera: bool = False,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        cfg.snapshot_dir.mkdir(parents=True, exist_ok=True)

        db = Database(cfg.db_path)
        hardware = HardwareManager(simulation_mode=simulation_mode)
        camera = CameraManager(
            snapshot_dir=cfg.snapshot_dir,
            prefer_synthetic=prefer_synthetic_camera,
        )
        camera.start()
        audio = AudioManager(
            sounds_dir=cfg.data_dir / "sounds",
            enabled=cfg.audio_enabled,
            volume=cfg.audio_volume,
            sink=cfg.audio_sink,
            bt_mac=cfg.audio_bt_mac,
        )
        audio.start()

        app.state.settings = cfg
        app.state.audio = audio
        app.state.db = db
        app.state.hardware = hardware
        app.state.camera = camera
        app.state.ws_manager = WebSocketManager()
        app.state.rules_engine = RulesEngine(db=db, hardware=hardware, camera=camera)
        app.state.rate_limiter = LoginRateLimiter(
            max_attempts=cfg.login_max_attempts_per_min, window_seconds=60
        )

        loop_task = asyncio.create_task(sensor_automation_loop(app))
        logger.info("Application directory: %s", Path(__file__).resolve().parent.parent)
        logger.info(
            "Smart Home server started (port=%s, remote_pin=%s, hardware=%s, camera=%s)",
            cfg.port,
            cfg.enable_remote_pin,
            "simulation" if hardware.is_simulation else "raspberry_pi",
            camera.backend_name,
        )
        try:
            yield
        finally:
            loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await loop_task
            camera.stop()
            audio.stop()
            hardware.close()
            db.close()
            logger.info("Smart Home server shut down cleanly")

    app = FastAPI(title="Smart Home Control Hub", version="1.0.0", lifespan=lifespan)

    # --- Public Health & Auth Routes ---

    @app.get("/api/health")
    async def health(request: Request) -> dict[str, str]:
        hw: HardwareManager = request.app.state.hardware
        cam: CameraManager = request.app.state.camera
        return {
            "status": "ok",
            "hardware_mode": "simulation" if hw.is_simulation else "raspberry_pi",
            "camera_backend": cam.backend_name,
        }

    @app.get("/api/auth/status")
    async def auth_status(request: Request) -> dict[str, bool]:
        s: Settings = request.app.state.settings
        client_ip = get_client_ip(request)
        return {
            "remote_pin_enabled": s.enable_remote_pin,
            "is_local": is_local_ip(client_ip),
            "authenticated": is_connection_authenticated(request, s),
        }

    @app.post("/api/login")
    async def login(
        payload: LoginRequest, request: Request, response: Response
    ) -> dict[str, bool]:
        s: Settings = request.app.state.settings
        limiter: LoginRateLimiter = request.app.state.rate_limiter
        client_ip = get_client_ip(request)

        if not limiter.check_and_record(client_ip):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many PIN attempts. Please wait 60 seconds.",
            )

        if not verify_pin(payload.pin, s):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid PIN",
            )

        set_session_cookie(request, response, s)
        return {"authenticated": True}

    @app.post("/api/kiosk/unlock", dependencies=[Depends(require_auth)])
    async def kiosk_pin_unlock(payload: LoginRequest, request: Request) -> dict[str, bool]:
        """PIN fallback for the card-locked kiosk sleep screen (lost card, no Arduino)."""
        s: Settings = request.app.state.settings
        limiter: LoginRateLimiter = request.app.state.rate_limiter
        db: Database = request.app.state.db
        if not limiter.check_and_record(get_client_ip(request)):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Prea multe încercări. Așteptați 60 de secunde.",
            )
        if not verify_pin(payload.pin, s):
            db.add_event(
                event_type="kiosk_pin_denied",
                severity="warning",
                message="PIN greșit la deblocarea ecranului",
                mode_at_event=db.get_mode(),
            )
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="PIN incorect")
        db.add_event(
            event_type="kiosk_pin_unlock",
            severity="info",
            message="Ecran deblocat cu PIN (fără card)",
            mode_at_event=db.get_mode(),
        )
        return {"ok": True}

    @app.post("/api/logout")
    async def logout(response: Response) -> dict[str, bool]:
        clear_session_cookie(response)
        return {"authenticated": False}

    # --- Protected Control & Telemetry Routes ---

    @app.get("/api/status", response_model=SystemSnapshot, dependencies=[Depends(require_auth)])
    async def get_status(request: Request) -> SystemSnapshot:
        return build_snapshot(request.app)

    @app.post("/api/mode", dependencies=[Depends(require_auth)])
    async def set_mode(payload: ModeUpdateRequest, request: Request) -> dict[str, object]:
        db: Database = request.app.state.db
        hw: HardwareManager = request.app.state.hardware
        ws_manager: WebSocketManager = request.app.state.ws_manager

        prev_mode = db.get_mode()
        db.set_mode(payload.mode)

        # Intuitive smart-home security transitions
        if payload.mode == "away":
            hw.set_device("door_lock", True)
        elif payload.mode == "home":
            db.set_alarm_active(False)

        if prev_mode != payload.mode:
            ev = db.add_event(
                event_type="mode_change",
                severity="info",
                message=f"System mode switched from {prev_mode.upper()} to {payload.mode.upper()}",
                mode_at_event=payload.mode,
            )
            await ws_manager.broadcast(
                {
                    "type": "security_event",
                    "data": ev.model_dump(),
                    "alarm_active": db.get_alarm_active(),
                }
            )

        await broadcast_state(request.app)
        return {"mode": payload.mode, "alarm_active": db.get_alarm_active()}

    @app.post("/api/devices/{device_id}", dependencies=[Depends(require_auth)])
    async def toggle_device(
        device_id: DeviceId, payload: DeviceToggleRequest, request: Request
    ) -> dict[str, object]:
        hw: HardwareManager = request.app.state.hardware
        devices = hw.set_device(device_id, payload.state)
        if device_id == "hallway_light":
            request.app.state.rules_engine.manual_hallway_control(payload.state)
        await broadcast_state(request.app)
        return {"device_id": device_id, "state": payload.state, "devices": devices}

    @app.get("/api/settings", response_model=AutomationSettings, dependencies=[Depends(require_auth)])
    async def get_automation_settings(request: Request) -> AutomationSettings:
        return request.app.state.db.get_automation_settings()

    @app.put("/api/settings", response_model=AutomationSettings, dependencies=[Depends(require_auth)])
    async def save_automation_settings(payload: AutomationSettings, request: Request) -> AutomationSettings:
        request.app.state.db.set_automation_settings(payload)
        request.app.state.hardware.configure_door_timeout(
            request.app.state.db.get_effective_automation_settings().door_unlock_seconds
        )
        await broadcast_state(request.app)
        return payload

    @app.put("/api/demo", dependencies=[Depends(require_auth)])
    async def set_demo_mode(payload: DemoModeRequest, request: Request) -> dict[str, object]:
        db: Database = request.app.state.db
        db.set_demo_mode(payload.enabled)
        effective = db.get_effective_automation_settings()
        request.app.state.hardware.configure_door_timeout(effective.door_unlock_seconds)
        await broadcast_state(request.app)
        return {"enabled": payload.enabled, "effective_automation_settings": effective.model_dump()}

    @app.post("/api/alarm/reset", dependencies=[Depends(require_auth)])
    async def reset_alarm(request: Request) -> dict[str, bool]:
        db: Database = request.app.state.db
        db.set_alarm_active(False)
        db.add_event(
            event_type="alarm_reset",
            severity="info",
            message="Security alarm silenced and reset by user",
            mode_at_event=db.get_mode(),
        )
        await broadcast_state(request.app)
        return {"alarm_active": False}

    @app.post("/api/sos", dependencies=[Depends(require_auth)])
    async def sos(request: Request) -> dict[str, object]:
        """Manual emergency button: raises the alarm and notifies immediately."""
        db: Database = request.app.state.db
        db.set_alarm_active(True)
        ev = db.add_event(
            event_type="sos_emergency",
            severity="critical",
            message="SOS: persoana a cerut ajutor de pe ecran",
            mode_at_event=db.get_mode(),
        )
        request.app.state.rules_engine.notify_event(ev)
        request.app.state.audio.say("Alertă S O S. Ajutorul a fost anunțat.")
        await request.app.state.ws_manager.broadcast(
            {"type": "security_event", "data": ev.model_dump(), "alarm_active": True}
        )
        await broadcast_state(request.app)
        return {"ok": True, "alarm_active": True, "event": ev.model_dump()}

    @app.get("/api/audio", dependencies=[Depends(require_auth)])
    async def audio_status(request: Request) -> dict[str, object]:
        return request.app.state.audio.status()

    @app.post("/api/audio/test", dependencies=[Depends(require_auth)])
    async def audio_test(payload: AudioTestRequest, request: Request) -> dict[str, object]:
        audio: AudioManager = request.app.state.audio
        if not audio.available:
            raise HTTPException(status_code=503, detail="Sistemul audio nu este disponibil")
        if payload.sound == "speech":
            queued = audio.say("Test boxă. Sistemul audio funcționează.") or audio.play("ok")
        else:
            queued = audio.play(payload.sound)
        return {"ok": queued, "audio": audio.status()}

    @app.get("/api/rules", dependencies=[Depends(require_auth)])
    async def list_rules(request: Request) -> dict[str, list[AutomationRule]]:
        db: Database = request.app.state.db
        return {"rules": db.list_rules()}

    @app.put("/api/rules/{rule_id}", response_model=AutomationRule, dependencies=[Depends(require_auth)])
    async def update_rule(
        rule_id: str, payload: RuleUpdateRequest, request: Request
    ) -> AutomationRule:
        db: Database = request.app.state.db
        updated = db.update_rule(rule_id, enabled=payload.enabled, threshold=payload.threshold)
        if updated is None:
            raise HTTPException(status_code=404, detail="Automation rule not found")
        await broadcast_state(request.app)
        return updated

    @app.get("/api/events", dependencies=[Depends(require_auth)])
    async def list_events(
        request: Request, limit: int = Query(default=50, ge=1, le=200)
    ) -> dict[str, object]:
        db: Database = request.app.state.db
        return {"events": db.list_events(limit=limit)}

    @app.post("/api/events/ack", dependencies=[Depends(require_auth)])
    async def ack_events(request: Request) -> dict[str, int]:
        db: Database = request.app.state.db
        count = db.ack_all_events()
        await broadcast_state(request.app)
        return {"acknowledged": count}

    @app.post("/api/camera/snapshot", dependencies=[Depends(require_auth)])
    async def manual_snapshot(request: Request) -> dict[str, object]:
        camera: CameraManager = request.app.state.camera
        db: Database = request.app.state.db
        filename = camera.capture_snapshot("manual")
        if not filename:
            raise HTTPException(status_code=503, detail="Camera frame unavailable")
        ev = db.add_event(
            event_type="manual_snapshot",
            severity="info",
            message="Manual camera snapshot captured",
            mode_at_event=db.get_mode(),
            snapshot_filename=filename,
        )
        await broadcast_state(request.app)
        return {"snapshot": filename, "event": ev.model_dump()}

    @app.get("/api/snapshots/{filename}", dependencies=[Depends(require_auth)])
    async def get_snapshot(filename: str, request: Request) -> FileResponse:
        s: Settings = request.app.state.settings
        # Prevent path traversal
        if Path(filename).name != filename or not filename.endswith(".jpg"):
            raise HTTPException(status_code=400, detail="Invalid snapshot filename")
        target = (s.snapshot_dir / filename).resolve()
        if not target.is_file() or target.parent != s.snapshot_dir.resolve():
            raise HTTPException(status_code=404, detail="Snapshot not found")
        return FileResponse(path=target, media_type="image/jpeg")

    @app.post("/api/simulate", dependencies=[Depends(require_auth)])
    async def simulate_event(
        payload: SimulateEventRequest, request: Request
    ) -> dict[str, object]:
        hw: HardwareManager = request.app.state.hardware
        camera: CameraManager = request.app.state.camera
        if not hw.is_simulation:
            raise HTTPException(
                status_code=400,
                detail="Simulation triggers are only available in simulation mode",
            )
        rules_engine: RulesEngine = request.app.state.rules_engine
        if payload.event == "fall":
            camera.simulate_fall()
            sensors = hw.read_sensors()
        elif payload.event == "inactivity":
            rules_engine.simulate_inactivity()
            sensors = hw.read_sensors()
        else:
            sensors = hw.trigger_simulation(payload.event, payload.value)
            if payload.event == "motion":
                camera.set_simulated_motion(6.0)
            elif payload.event == "reset":
                camera.reset_simulation()
                rules_engine.reset_simulation()
        await broadcast_state(request.app)
        return {"ok": True, "sensors": sensors}

    # --- Real-Time WebSocket & MJPEG Video Feed ---

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        s: Settings = websocket.app.state.settings
        ws_manager: WebSocketManager = websocket.app.state.ws_manager

        if not is_connection_authenticated(websocket, s):
            await websocket.close(code=4401)
            return

        await ws_manager.connect(websocket)
        try:
            # Send immediate initial state snapshot
            snapshot = build_snapshot(websocket.app)
            await websocket.send_json(
                {"type": "state_update", "data": snapshot.model_dump()}
            )
            while True:
                msg = await websocket.receive_json()
                if isinstance(msg, dict) and msg.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            await ws_manager.disconnect(websocket)

    @app.get("/video_feed", dependencies=[Depends(require_auth)])
    async def video_feed(request: Request) -> StreamingResponse:
        camera: CameraManager = request.app.state.camera

        async def frame_generator() -> AsyncGenerator[bytes, None]:
            while True:
                if await request.is_disconnected():
                    break
                frame = camera.get_jpeg_frame()
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
                )
                await asyncio.sleep(0.08)

        return StreamingResponse(
            frame_generator(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    # --- Static Frontend Mounted Last at "/" ---
    if cfg.frontend_dir.is_dir():
        app.mount(
            "/",
            StaticFiles(directory=str(cfg.frontend_dir), html=True),
            name="frontend",
        )

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "backend.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )

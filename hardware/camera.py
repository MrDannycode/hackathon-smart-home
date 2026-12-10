"""Camera abstraction for Raspberry Pi HD Camera and laptop fallback.

Selection priority:
1. Picamera2 (Raspberry Pi OS CSI camera)
2. OpenCV VideoCapture(0) (USB / laptop webcam)
3. Synthetic live MJPEG test generator (headless / no webcam)

Includes lightweight frame-differencing motion detection, anonymous activity
metadata (person present, motion level, posture, inactivity, fall flag) computed
in RAM by ``hardware.vision.ActivityAnalyzer``, and JPEG snapshot capture for
security events.
"""

from __future__ import annotations

import io
import logging
import math
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image, ImageDraw

from hardware.vision import ActivityAnalyzer

logger = logging.getLogger(__name__)

try:
    import cv2  # type: ignore
except ImportError:  # pragma: no cover
    cv2 = None


class CameraManager:
    """Thread-safe camera manager providing JPEG frames, motion detection, and snapshots."""

    def __init__(
        self,
        snapshot_dir: Path,
        width: int = 640,
        height: int = 360,
        fps: int = 12,
        prefer_synthetic: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._snapshot_dir = Path(snapshot_dir)
        self._snapshot_dir.mkdir(parents=True, exist_ok=True)
        self._width = width
        self._height = height
        self._fps = fps
        self._prefer_synthetic = prefer_synthetic

        self._lock = threading.RLock()
        self._backend_name = "synthetic"
        self._picam: Any = None
        self._cv_cap: Any = None

        self._prev_gray: np.ndarray | None = None
        self._motion_detected = False
        self._last_real_frame_at: float | None = None
        self._simulated_motion_until = 0.0
        self._analyzer = ActivityAnalyzer(clock=clock)
        self._sim_fall_started_at: float | None = None
        self._sim_fall_stand_seconds = 1.5
        self._sim_fall_duration = 25.0
        self._last_frame_jpeg: bytes = b""
        self._running = False
        self._worker_thread: threading.Thread | None = None

    @property
    def backend_name(self) -> str:
        """Return active camera backend: 'picamera2', 'opencv', or 'synthetic'."""
        return self._backend_name

    @property
    def has_physical_camera(self) -> bool:
        return self._backend_name != "synthetic" or self._last_real_frame_at is not None

    def get_real_motion(self) -> tuple[bool, bool]:
        """Return (available, detected), excluding synthetic and stale frames."""
        with self._lock:
            available = (
                self._backend_name != "synthetic" and self._last_real_frame_at is not None
                and time.monotonic() - self._last_real_frame_at < 2.0
            )
            return available, available and self._motion_detected

    def start(self) -> None:
        """Initialize the best available camera backend and start capture loop."""
        with self._lock:
            if self._running:
                return
            self._select_backend()
            self._running = True
            self._last_frame_jpeg = self._capture_single_jpeg()
            self._worker_thread = threading.Thread(
                target=self._capture_loop, name="camera-capture", daemon=True
            )
            self._worker_thread.start()
            logger.info("CameraManager started with backend=%s", self._backend_name)

    def stop(self) -> None:
        """Stop capture thread and release camera hardware."""
        with self._lock:
            self._running = False
        if self._worker_thread is not None:
            self._worker_thread.join(timeout=2.0)
            self._worker_thread = None

        with self._lock:
            if self._picam is not None:
                try:
                    self._picam.stop()
                    self._picam.close()
                except Exception:
                    pass
                self._picam = None
            if self._cv_cap is not None:
                try:
                    self._cv_cap.release()
                except Exception:
                    pass
                self._cv_cap = None

    def _select_backend(self) -> None:
        if self._prefer_synthetic:
            self._backend_name = "synthetic"
            return

        # 1. Try Picamera2 (Raspberry Pi CSI Camera)
        picam = None
        try:
            from picamera2 import Picamera2  # type: ignore

            if not Picamera2.global_camera_info():
                raise RuntimeError(
                    "libcamera sees no CSI camera (check ribbon cable / "
                    "`rpicam-hello --list-cameras`)"
                )
            picam = Picamera2()
            # Picamera2 names formats after the libcamera/DRM convention:
            # "BGR888" yields arrays in [R, G, B] order (what PIL expects),
            # "RGB888" yields [B, G, R]. Using RGB888 swapped red and blue.
            kwargs: dict[str, Any] = {}
            transform = self._picamera_transform()
            if transform is not None:
                kwargs["transform"] = transform
            config = picam.create_video_configuration(
                main={"size": (self._width, self._height), "format": "BGR888"},
                controls={"FrameRate": float(self._fps)},
                **kwargs,
            )
            picam.configure(config)
            picam.start()
            self._picam = picam
            self._backend_name = "picamera2"
            return
        except Exception as exc:
            # Release a half-initialised camera, otherwise libcamera keeps it
            # locked ("Device or resource busy") until the process exits.
            if picam is not None:
                try:
                    picam.close()
                except Exception:
                    pass
            logger.warning("Picamera2 unavailable: %s", exc)

        # 2. Try OpenCV webcam
        if cv2 is not None:
            try:
                cap = cv2.VideoCapture(0)
                if cap.isOpened():
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, self._width)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self._height)
                    ret, _ = cap.read()
                    if ret:
                        self._cv_cap = cap
                        self._backend_name = "opencv"
                        return
                cap.release()
            except Exception as exc:
                logger.warning("OpenCV webcam unavailable: %s", exc)

        # 3. Fallback to synthetic generator
        logger.warning("No physical camera found; using synthetic camera frames")
        self._backend_name = "synthetic"

    @staticmethod
    def _picamera_transform() -> Any:
        """Optional flip from CAMERA_HFLIP / CAMERA_VFLIP (both = rotate 180)."""
        hflip = os.getenv("CAMERA_HFLIP", "").strip().lower() in {"1", "true", "yes", "on"}
        vflip = os.getenv("CAMERA_VFLIP", "").strip().lower() in {"1", "true", "yes", "on"}
        if not (hflip or vflip):
            return None
        from libcamera import Transform  # type: ignore

        return Transform(hflip=int(hflip), vflip=int(vflip))

    def _capture_loop(self) -> None:
        interval = 1.0 / max(1, self._fps)
        errors = 0
        while self._running:
            t0 = time.monotonic()
            try:
                jpeg = self._capture_single_jpeg()
                with self._lock:
                    self._last_frame_jpeg = jpeg
            except Exception as exc:
                errors += 1
                if errors in (1, 10) or errors % 100 == 0:
                    logger.warning("Camera capture error (%d): %s", errors, exc)
            else:
                errors = 0
            elapsed = time.monotonic() - t0
            sleep_for = interval - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)

    def _capture_single_jpeg(self) -> bytes:
        frame_rgb: np.ndarray | None = None

        if self._backend_name == "picamera2" and self._picam is not None:
            frame_rgb = self._picam.capture_array()
        elif self._backend_name == "opencv" and self._cv_cap is not None and cv2 is not None:
            ok, frame_bgr = self._cv_cap.read()
            if ok and frame_bgr is not None:
                frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
            else:
                logger.warning("OpenCV camera disconnected; falling back to synthetic")
                self._backend_name = "synthetic"

        if frame_rgb is None:
            return self._render_synthetic_jpeg()

        self._evaluate_motion(frame_rgb)
        self._analyze_activity(frame_rgb)
        with self._lock:
            self._last_real_frame_at = time.monotonic()
        self._overlay_hud(frame_rgb)
        return self._encode_rgb_to_jpeg(frame_rgb)

    def _analyze_activity(self, frame: np.ndarray) -> None:
        """Feed the anonymous activity analyzer; never let it break capture."""
        try:
            self._analyzer.update(frame)
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("Activity analysis error: %s", exc)

    def _evaluate_motion(self, frame_rgb: np.ndarray) -> None:
        """Lightweight frame-differencing motion detection hook."""
        if cv2 is None:
            return
        gray = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2GRAY)
        gray = cv2.GaussianBlur(gray, (15, 15), 0)

        if self._prev_gray is None:
            self._prev_gray = gray
            self._motion_detected = False
            return

        delta = cv2.absdiff(self._prev_gray, gray)
        thresh = cv2.threshold(delta, 25, 255, cv2.THRESH_BINARY)[1]
        changed_pixels = int(np.count_nonzero(thresh))
        # Blend background gently so stationary objects adapt
        self._prev_gray = cv2.addWeighted(self._prev_gray, 0.85, gray, 0.15, 0)

        min_changed = int(frame_rgb.shape[0] * frame_rgb.shape[1] * 0.015)
        self._motion_detected = changed_pixels > min_changed

    def _overlay_hud(self, frame_rgb: np.ndarray) -> None:
        """Draw lightweight timestamp & motion status on live camera frames."""
        if cv2 is None:
            return
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cv2.putText(
            frame_rgb,
            f"CAM-01 | {self._backend_name.upper()} | {ts}",
            (14, 26),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (226, 232, 240),
            1,
            cv2.LINE_AA,
        )
        if self.check_motion():
            cv2.rectangle(
                frame_rgb,
                (10, 10),
                (frame_rgb.shape[1] - 10, frame_rgb.shape[0] - 10),
                (239, 68, 68),
                2,
            )
            cv2.putText(
                frame_rgb,
                "MOTION DETECTED",
                (14, frame_rgb.shape[0] - 16),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (248, 113, 113),
                2,
                cv2.LINE_AA,
            )

    def _render_synthetic_jpeg(self) -> bytes:
        """Generate a clean synthetic security camera frame when no camera is attached."""
        w, h = self._width, self._height
        img = Image.new("RGB", (w, h), color=(15, 23, 42))
        draw = ImageDraw.Draw(img)

        # Subtle architectural room grid
        for x in range(0, w, 40):
            draw.line([(x, 0), (x, h)], fill=(25, 36, 58), width=1)
        for y in range(0, h, 40):
            draw.line([(0, y), (w, y)], fill=(25, 36, 58), width=1)

        # Simulated hallway perspective lines
        draw.polygon(
            [(0, h), (140, 210), (w - 140, 210), (w, h)],
            outline=(51, 65, 85),
            fill=(20, 30, 50),
        )
        draw.rectangle([140, 70, w - 140, 210], outline=(51, 65, 85), width=2)
        # Doorway outline
        draw.rectangle([265, 95, 375, 210], outline=(71, 85, 105), width=2)

        now_mono = self._clock()
        sim_motion = now_mono < self._simulated_motion_until
        fall_phase = self._sim_fall_phase(now_mono)

        # Animated scanner / patrol dot
        t = now_mono * 1.4
        px = int(w / 2 + math.sin(t) * 110)
        py = int(245 + math.cos(t * 0.7) * 20)

        show_dot = False
        if fall_phase == "standing":
            fx, fy = w // 2, 245
            draw.ellipse([fx - 20, fy - 120, fx + 20, fy - 80], fill=(248, 113, 113))
            draw.rectangle([fx - 27, fy - 76, fx + 27, fy + 30], fill=(239, 68, 68))
        elif fall_phase == "lying":
            fx, fy = w // 2, 262
            draw.ellipse([fx - 92, fy - 20, fx - 50, fy + 20], fill=(248, 113, 113))
            draw.rectangle([fx - 48, fy - 20, fx + 88, fy + 22], fill=(239, 68, 68))
        elif sim_motion:
            # Draw prominent person/motion bounding box
            box_x1, box_y1 = px - 36, py - 85
            box_x2, box_y2 = px + 36, py + 20
            draw.rectangle([box_x1, box_y1, box_x2, box_y2], outline=(239, 68, 68), width=3)
            draw.ellipse([px - 14, py - 78, px + 14, py - 50], fill=(248, 113, 113))
            draw.rectangle([px - 18, py - 48, px + 18, py + 10], fill=(239, 68, 68))
            draw.text((box_x1, max(36, box_y1 - 16)), "MOTION / PERSON 94%", fill=(252, 165, 165))
        else:
            show_dot = True

        # Anonymous activity analysis sees the scene without the cosmetic patrol
        # dot and the HUD, so only a (simulated) person changes the result.
        self._analyze_activity(np.asarray(img)[34:])
        if show_dot:
            draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=(56, 189, 248))

        # Top HUD bar
        draw.rectangle([0, 0, w, 32], fill=(9, 14, 26))
        if int(now_mono * 2) % 2 == 0:
            draw.ellipse([12, 10, 22, 20], fill=(239, 68, 68))
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        draw.text((30, 10), f"REC | LIVING ROOM CAM-01 | SIMULATED | {ts}", fill=(226, 232, 240))

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=78)
        return buf.getvalue()

    def _sim_fall_phase(self, now: float) -> str:
        """Return 'standing', 'lying' or 'none' for the simulated fall scenario."""
        started = self._sim_fall_started_at
        if started is None:
            return "none"
        elapsed = now - started
        if elapsed < 0:
            return "none"
        if elapsed < self._sim_fall_stand_seconds:
            return "standing"
        if elapsed < self._sim_fall_stand_seconds + self._sim_fall_duration:
            return "lying"
        self._sim_fall_started_at = None
        return "none"

    @staticmethod
    def _encode_rgb_to_jpeg(frame_rgb: np.ndarray) -> bytes:
        img = Image.fromarray(frame_rgb)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=78)
        return buf.getvalue()

    def set_simulated_motion(self, duration_sec: float = 6.0) -> None:
        """Activate synthetic motion indicator for demos/tests."""
        with self._lock:
            if duration_sec <= 0:
                self._simulated_motion_until = 0.0
            else:
                self._simulated_motion_until = self._clock() + duration_sec

    def simulate_fall(self, duration_sec: float = 25.0, stand_seconds: float = 1.5) -> None:
        """Demo: a person stands, then collapses and stays on the floor.

        With the synthetic camera this runs through the real analysis pipeline.
        With a physical camera the result is overlaid on the metadata and marked
        ``simulated`` (a real camera cannot be told to show a fall).
        """
        with self._lock:
            self._analyzer.clear_fall()
            self._sim_fall_stand_seconds = max(0.2, float(stand_seconds))
            self._sim_fall_duration = max(1.0, float(duration_sec))
            self._sim_fall_started_at = self._clock()

    def reset_simulation(self) -> None:
        """Stop simulated motion/fall scenarios and clear the fall flag."""
        with self._lock:
            self._simulated_motion_until = 0.0
            self._sim_fall_started_at = None
            self._analyzer.clear_fall()

    def get_activity(self) -> dict[str, object]:
        """Return anonymous activity metadata (no image data)."""
        with self._lock:
            meta = self._analyzer.snapshot()
            meta["simulated"] = self._backend_name == "synthetic"
            started = self._sim_fall_started_at
            if self._backend_name != "synthetic" and started is not None:
                elapsed = self._clock() - started
                confirm = self._analyzer.fall_confirm_seconds
                if self._sim_fall_stand_seconds + confirm <= elapsed < self._sim_fall_stand_seconds + self._sim_fall_duration:
                    meta.update(person_detected=True, posture="lying", fall_alert=True, simulated=True)
            return meta

    def check_motion(self) -> bool:
        """Return True if camera motion or simulated motion is active."""
        with self._lock:
            return self._motion_detected or (self._clock() < self._simulated_motion_until)

    def get_jpeg_frame(self) -> bytes:
        """Return the most recent JPEG-encoded camera frame."""
        with self._lock:
            if not self._last_frame_jpeg:
                self._last_frame_jpeg = self._capture_single_jpeg()
            return self._last_frame_jpeg

    def capture_snapshot(self, prefix: str = "alert") -> str | None:
        """Save the current JPEG frame to disk and return its filename."""
        jpeg = self.get_jpeg_frame()
        if not jpeg:
            return None
        safe_prefix = "".join(c for c in prefix if c.isalnum() or c in {"-", "_"}) or "alert"
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        short_id = uuid.uuid4().hex[:6]
        filename = f"{safe_prefix}_{stamp}_{short_id}.jpg"
        dest = self._snapshot_dir / filename
        dest.write_bytes(jpeg)
        return filename

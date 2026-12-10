"""Anonymous activity analysis for fall / motion monitoring.

Frames are consumed in RAM and reduced to a tiny grayscale grid. Nothing is
stored or returned except plain metadata (presence, motion level, posture,
inactivity time, fall flag). This is a lightweight heuristic intended for a
demo / assistive indicator, NOT a certified medical fall-detection device.

Pipeline per frame
------------------
1. Downscale to ~160 px wide grayscale (``frame[::k, ::k]``), discard the frame.
2. Compare with a slowly adapting background: a person who stops moving stays
   "foreground" (background pixels adapt quickly, foreground pixels very slowly).
3. Foreground bounding box -> posture from the height/width ratio.
4. Fall = person was upright, then lies down within ``fall_window_seconds``
   and stays down for ``fall_confirm_seconds``. Getting up clears the alert.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

import numpy as np

UPRIGHT_ASPECT = 1.15  # bbox height / width at or above this -> upright
LYING_ASPECT = 0.80  # at or below this -> lying


class ActivityAnalyzer:
    """Turns a stream of frames into anonymous activity metadata."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        *,
        target_width: int = 160,
        diff_threshold: float = 25.0,
        min_person_fraction: float = 0.015,
        motion_scale: float = 0.05,
        fall_window_seconds: float = 2.5,
        fall_confirm_seconds: float = 3.0,
        recover_seconds: float = 1.5,
    ) -> None:
        self._clock = clock
        self._target_width = target_width
        self._diff_threshold = diff_threshold
        self._min_person_fraction = min_person_fraction
        self._motion_scale = motion_scale
        self.fall_window_seconds = fall_window_seconds
        self.fall_confirm_seconds = fall_confirm_seconds
        self._recover_seconds = recover_seconds

        self._lock = threading.Lock()
        self._bg: np.ndarray | None = None
        self._prev: np.ndarray | None = None
        self._reset_state(self._clock())

    # ------------------------------------------------------------------ state
    def _reset_state(self, now: float) -> None:
        self._person = False
        self._motion_level = 0.0
        self._posture = "none"
        self._last_activity_at = now
        self._last_upright_at: float | None = None
        self._upright_since: float | None = None
        self._lying_since: float | None = None
        self._fall_candidate = False
        self._fall_alert = False

    def reset(self) -> None:
        """Forget the background and all state (e.g. after a demo reset)."""
        with self._lock:
            self._bg = None
            self._prev = None
            self._reset_state(self._clock())

    def clear_fall(self) -> None:
        with self._lock:
            self._fall_candidate = False
            self._fall_alert = False
            self._lying_since = None

    # ----------------------------------------------------------------- update
    def update(self, frame: np.ndarray) -> None:
        """Analyse one RGB/gray frame. The frame is not kept."""
        gray = self._to_small_gray(frame)
        now = self._clock()
        with self._lock:
            if self._bg is None or self._bg.shape != gray.shape:
                self._bg = gray.copy()
                self._prev = gray
                return

            fg = np.abs(gray - self._bg) > self._diff_threshold
            fg_fraction = float(fg.mean())

            # Global change (lights switched, camera auto-exposure): relearn quietly.
            if fg_fraction > 0.5:
                self._bg = gray.copy()
                self._prev = gray
                self._person = False
                self._posture = "none"
                self._motion_level = 0.0
                return

            moved = np.abs(gray - self._prev) > self._diff_threshold
            self._motion_level = float(min(1.0, moved.mean() / self._motion_scale))
            self._prev = gray

            # Pixels that are background adapt quickly, a standing/lying person barely.
            rate = np.where(fg, 0.002, 0.05).astype(np.float32)
            self._bg += (gray - self._bg) * rate

            self._person = fg_fraction >= self._min_person_fraction
            if self._person:
                ys, xs = np.nonzero(fg)
                y0, y1 = np.percentile(ys, [2, 98])
                x0, x1 = np.percentile(xs, [2, 98])
                height = max(1.0, float(y1 - y0 + 1))
                width = max(1.0, float(x1 - x0 + 1))
                aspect = height / width
                if aspect >= UPRIGHT_ASPECT:
                    self._posture = "upright"
                elif aspect <= LYING_ASPECT:
                    self._posture = "lying"
                else:
                    self._posture = "bent"
            else:
                self._posture = "none"

            if self._motion_level >= 0.02:
                self._last_activity_at = now

            self._update_fall_state(now)

    def _update_fall_state(self, now: float) -> None:
        if self._posture == "upright":
            self._last_upright_at = now
            self._lying_since = None
            if self._upright_since is None:
                self._upright_since = now
            # Standing back up for a moment clears a candidate or a confirmed fall.
            if now - self._upright_since >= self._recover_seconds:
                self._fall_candidate = False
                self._fall_alert = False
            return

        self._upright_since = None
        if self._posture == "lying":
            if self._lying_since is None:
                self._lying_since = now
                # Only a person who WAS upright just before counts as a fall;
                # someone already resting on a sofa when first seen does not.
                if (
                    self._last_upright_at is not None
                    and now - self._last_upright_at <= self.fall_window_seconds
                ):
                    self._fall_candidate = True
            if self._fall_candidate and now - self._lying_since >= self.fall_confirm_seconds:
                self._fall_alert = True
        elif self._posture == "none":
            # Person left the field of view: stop an unconfirmed candidate.
            if not self._fall_alert:
                self._fall_candidate = False
            self._lying_since = None
        else:  # bent / sitting: not lying, keep a confirmed alert but drop candidates
            if not self._fall_alert:
                self._fall_candidate = False
            self._lying_since = None

    # ----------------------------------------------------------------- output
    def snapshot(self) -> dict[str, object]:
        """Return anonymous metadata only."""
        now = self._clock()
        with self._lock:
            return {
                "person_detected": bool(self._person),
                "motion_level": round(float(self._motion_level), 2),
                "inactivity_seconds": round(max(0.0, now - self._last_activity_at), 1),
                "posture": self._posture,
                "fall_alert": bool(self._fall_alert),
            }

    # ---------------------------------------------------------------- helpers
    def _to_small_gray(self, frame: np.ndarray) -> np.ndarray:
        arr = np.asarray(frame)
        step = max(1, arr.shape[1] // self._target_width)
        small = arr[::step, ::step]
        if small.ndim == 3:
            small = small[..., :3].mean(axis=2)
        return small.astype(np.float32)

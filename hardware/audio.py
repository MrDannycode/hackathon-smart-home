"""Audio notifications on a speaker (Bluetooth speaker on the Raspberry Pi).

The sounds are generated with the standard library on first start, so the
project needs no audio files and no extra Python packages:

- ``siren``  : two-tone siren, looped while the alarm is active
- ``chime``  : "ding-dong" when the door is unlocked
- ``denied`` : short low buzz for an unauthorized card
- ``ok``     : short high beep (speaker test)

Playback backends, picked automatically:

- Linux (Raspberry Pi OS): ``paplay`` (PulseAudio / PipeWire, follows the
  default output, so a connected Bluetooth speaker), then ``pw-play``, then ``aplay``
- Windows: ``winsound`` (laptop speakers, for development)
- macOS: ``afplay``

Spoken messages use ``espeak-ng`` (Romanian voice) when it is installed;
otherwise only the tones are played.

This module must not import FastAPI, SQLite or HTTP types (see AGENTS.md).
"""

from __future__ import annotations

import hashlib
import logging
import math
import platform
import shutil
import struct
import subprocess
import threading
import time
import wave
from collections import deque
from pathlib import Path

logger = logging.getLogger(__name__)

SAMPLE_RATE = 22050
SOUND_NAMES = ("siren", "chime", "denied", "ok")
# Pause between two siren loops, so spoken messages can be heard in between.
SIREN_GAP_SECONDS = 0.3
BT_CHECK_INTERVAL_SECONDS = 30.0


def _tone(freq: float, seconds: float, volume: float = 0.6, fade: float = 0.01) -> list[float]:
    count = int(SAMPLE_RATE * seconds)
    fade_n = max(1, int(SAMPLE_RATE * fade))
    out = []
    for i in range(count):
        env = min(1.0, i / fade_n, (count - i) / fade_n)
        out.append(volume * env * math.sin(2 * math.pi * freq * i / SAMPLE_RATE))
    return out


def _bell(freq: float, seconds: float, volume: float = 0.6) -> list[float]:
    """Decaying tone with an overtone, sounds like a door bell."""
    count = int(SAMPLE_RATE * seconds)
    out = []
    for i in range(count):
        t = i / SAMPLE_RATE
        env = math.exp(-3.5 * t) * min(1.0, i / 60)
        s = math.sin(2 * math.pi * freq * t) + 0.35 * math.sin(2 * math.pi * freq * 2.76 * t)
        out.append(volume * env * s / 1.35)
    return out


def _silence(seconds: float) -> list[float]:
    return [0.0] * int(SAMPLE_RATE * seconds)


def _siren() -> list[float]:
    """Sweeping two-tone siren, ~1.6 s, loopable."""
    out: list[float] = []
    phase = 0.0
    seconds = 1.6
    count = int(SAMPLE_RATE * seconds)
    for i in range(count):
        t = i / SAMPLE_RATE
        # Sweep 650 Hz -> 1300 Hz and back once per loop.
        freq = 650 + 650 * (0.5 - 0.5 * math.cos(2 * math.pi * t / seconds))
        phase += 2 * math.pi * freq / SAMPLE_RATE
        out.append(0.55 * math.sin(phase))
    return out


def _synthesize(name: str) -> list[float]:
    if name == "siren":
        return _siren()
    if name == "chime":
        return _bell(880, 0.6) + _bell(660, 1.0)
    if name == "denied":
        return _tone(220, 0.18, 0.5) + _silence(0.08) + _tone(180, 0.35, 0.5)
    if name == "ok":
        return _tone(1046, 0.15, 0.5) + _silence(0.05) + _tone(1318, 0.2, 0.5)
    raise ValueError(f"Unknown sound: {name}")


def _write_wav(path: Path, samples: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = b"".join(struct.pack("<h", int(max(-1.0, min(1.0, s)) * 32767)) for s in samples)
    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(frames)
    tmp.replace(path)


def _wav_seconds(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as wav:
            return wav.getnframes() / float(wav.getframerate())
    except Exception:
        return 2.0


class AudioManager:
    """Non-blocking sound player: one background thread, never blocks the API."""

    def __init__(
        self,
        sounds_dir: Path,
        enabled: bool = True,
        volume: int = 80,
        sink: str | None = None,
        bt_mac: str | None = None,
        tts_voice: str = "ro",
    ) -> None:
        self._sounds_dir = Path(sounds_dir)
        self._enabled = enabled
        self._volume = max(0, min(100, int(volume)))
        self._sink = sink or None
        self._bt_mac = (bt_mac or "").strip().upper() or None
        self._tts_voice = tts_voice
        self._system = platform.system()

        self._cond = threading.Condition()
        self._queue: deque[tuple[str, str]] = deque(maxlen=8)  # ("sound"|"say", value)
        self._alarm = False
        self._running = False
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self._stop_current = threading.Event()

        self._bt_connected: bool | None = None
        self._bt_last_check = 0.0
        self._last_error: str | None = None
        self._last_played: str | None = None

        self._player = self._detect_player() if enabled else None
        self._tts = (shutil.which("espeak-ng") or shutil.which("espeak")) if enabled else None

    # ------------------------------------------------------------------ setup

    def _detect_player(self) -> str | None:
        if self._system == "Windows":
            try:
                import winsound  # noqa: F401
                return "winsound"
            except ImportError:
                return None
        if self._system == "Darwin" and shutil.which("afplay"):
            return "afplay"
        for cmd in ("paplay", "pw-play", "aplay"):
            if shutil.which(cmd):
                return cmd
        return None

    @property
    def backend_name(self) -> str:
        return self._player or "none"

    def start(self) -> None:
        if not self._enabled:
            logger.info("Audio disabled (AUDIO_ENABLED=0)")
            return
        if self._player is None:
            logger.warning("Audio: no player found (install pulseaudio-utils or alsa-utils)")
            return
        for name in SOUND_NAMES:
            path = self._sounds_dir / f"{name}.wav"
            if not path.is_file():
                try:
                    _write_wav(path, _synthesize(name))
                except Exception as exc:
                    logger.warning("Audio: could not create %s: %s", path, exc)
        self._running = True
        self._thread = threading.Thread(target=self._worker, name="audio", daemon=True)
        self._thread.start()
        logger.info(
            "Audio ready (player=%s, tts=%s, sink=%s, bluetooth=%s)",
            self._player, bool(self._tts), self._sink or "default", self._bt_mac or "-",
        )

    def stop(self) -> None:
        with self._cond:
            self._running = False
            self._alarm = False
            self._queue.clear()
            self._cond.notify_all()
        self._interrupt()
        if self._thread:
            self._thread.join(timeout=3)

    # ------------------------------------------------------------------ public

    @property
    def available(self) -> bool:
        return self._running

    def play(self, name: str) -> bool:
        if name not in SOUND_NAMES or not self._running:
            return False
        with self._cond:
            self._queue.append(("sound", name))
            self._cond.notify_all()
        return True

    def say(self, text: str) -> bool:
        """Speak a short message (needs espeak-ng); silently skipped otherwise."""
        if not self._running or not self._tts or not text.strip():
            return False
        with self._cond:
            self._queue.append(("say", text.strip()[:200]))
            self._cond.notify_all()
        return True

    def announce(self, sound: str, text: str | None = None) -> None:
        """Tone, then (if TTS is installed) the spoken message."""
        self.play(sound)
        if text:
            self.say(text)

    def set_alarm(self, active: bool) -> None:
        """Loop the siren while the alarm is active. Idempotent, safe at 1 Hz."""
        if not self._running:
            return
        with self._cond:
            if self._alarm == active:
                return
            self._alarm = active
            self._cond.notify_all()
        if not active:
            self._interrupt()

    def status(self) -> dict[str, object]:
        return {
            "enabled": self._enabled,
            "available": self._running,
            "player": self.backend_name,
            "tts": bool(self._tts),
            "sink": self._sink,
            "bluetooth_mac_configured": bool(self._bt_mac),
            "bluetooth_connected": self._bt_connected,
            "volume": self._volume,
            "alarm_siren": self._alarm,
            "last_played": self._last_played,
            "last_error": self._last_error,
        }

    # ------------------------------------------------------------------ worker

    def _worker(self) -> None:
        while True:
            with self._cond:
                while self._running and not self._queue and not self._alarm:
                    self._cond.wait(timeout=BT_CHECK_INTERVAL_SECONDS)
                    if self._running and not self._queue and not self._alarm:
                        break  # periodic Bluetooth check while idle
                if not self._running:
                    return
                item = self._queue.popleft() if self._queue else None
                alarm = self._alarm
            self._ensure_bluetooth()
            try:
                if item is not None:
                    kind, value = item
                    if kind == "sound":
                        self._play_file(self._sounds_dir / f"{value}.wav")
                    else:
                        self._speak(value)
                    self._last_played = value if kind == "sound" else "speech"
                elif alarm:
                    self._play_file(self._sounds_dir / "siren.wav")
                    self._last_played = "siren"
                    time.sleep(SIREN_GAP_SECONDS)
            except Exception as exc:  # never let the thread die
                self._last_error = str(exc)
                logger.warning("Audio playback failed: %s", exc)
                time.sleep(1.0)

    def _interrupt(self) -> None:
        self._stop_current.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    def _play_file(self, path: Path) -> None:
        if not path.is_file():
            raise FileNotFoundError(path)
        self._stop_current.clear()
        if self._player == "winsound":
            import winsound

            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
            end = time.monotonic() + _wav_seconds(path)
            while time.monotonic() < end:
                if self._stop_current.wait(0.05):
                    winsound.PlaySound(None, 0)
                    break
            return

        cmd: list[str]
        if self._player == "paplay":
            cmd = ["paplay", f"--volume={int(65536 * self._volume / 100)}"]
            if self._sink:
                cmd.append(f"--device={self._sink}")
        elif self._player == "pw-play":
            cmd = ["pw-play", f"--volume={self._volume / 100:.2f}"]
            if self._sink:
                cmd.append(f"--target={self._sink}")
        elif self._player == "aplay":
            cmd = ["aplay", "-q"]
            if self._sink:
                cmd += ["-D", self._sink]
        else:  # afplay
            cmd = ["afplay", "-v", f"{self._volume / 100:.2f}"]
        cmd.append(str(path))
        self._run(cmd, timeout=_wav_seconds(path) + 5)

    def _run(self, cmd: list[str], timeout: float) -> None:
        self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            _, err = self._proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.communicate()
            raise RuntimeError(f"{cmd[0]} timed out")
        finally:
            proc, self._proc = self._proc, None
        if proc.returncode not in (0, None) and not self._stop_current.is_set():
            message = (err or b"").decode(errors="replace").strip()
            raise RuntimeError(f"{cmd[0]} exited {proc.returncode}: {message[:200]}")
        self._last_error = None

    def _speak(self, text: str) -> None:
        """Render speech to a cached WAV (same message -> same file), then play it."""
        digest = hashlib.sha1(f"{self._tts_voice}|{text}".encode()).hexdigest()[:12]
        path = self._sounds_dir / f"tts_{digest}.wav"
        if not path.is_file():
            subprocess.run(
                [self._tts, "-v", self._tts_voice, "-s", "150", "-w", str(path), text],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=True,
            )
        self._play_file(path)

    def _ensure_bluetooth(self) -> None:
        """Reconnect a trusted Bluetooth speaker that went to sleep (Linux only)."""
        if not self._bt_mac or self._system != "Linux" or not shutil.which("bluetoothctl"):
            return
        now = time.monotonic()
        if self._bt_connected and now - self._bt_last_check < BT_CHECK_INTERVAL_SECONDS:
            return
        if not self._bt_connected and now - self._bt_last_check < 10.0:
            return
        self._bt_last_check = now
        try:
            info = subprocess.run(
                ["bluetoothctl", "info", self._bt_mac],
                capture_output=True, text=True, timeout=5,
            ).stdout
            if "Connected: yes" in info:
                self._bt_connected = True
                return
            logger.info("Audio: connecting Bluetooth speaker %s", self._bt_mac)
            subprocess.run(
                ["bluetoothctl", "connect", self._bt_mac],
                capture_output=True, text=True, timeout=15,
            )
            info = subprocess.run(
                ["bluetoothctl", "info", self._bt_mac],
                capture_output=True, text=True, timeout=5,
            ).stdout
            self._bt_connected = "Connected: yes" in info
            if self._bt_connected:
                time.sleep(2.0)  # let PipeWire switch the default output to the speaker
            else:
                logger.warning("Audio: Bluetooth speaker %s not connected", self._bt_mac)
        except Exception as exc:
            self._bt_connected = False
            logger.warning("Audio: bluetoothctl failed: %s", exc)

"""Speaker notifications: generated sounds, siren loop, door/card announcements."""
import time
import wave

from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from hardware.audio import SOUND_NAMES, AudioManager


def _settings(tmp_path, **extra):
    return Settings(data_dir=tmp_path, db_path=tmp_path / 'test.db', snapshot_dir=tmp_path / 'snapshots', **extra)


class RecordingAudio(AudioManager):
    """Real worker thread and WAV generation; playback only records the file name."""

    def __init__(self, sounds_dir, tts=False):
        super().__init__(sounds_dir=sounds_dir, enabled=True)
        self._player = 'test'
        self._tts = 'espeak-ng' if tts else None
        self.played = []

    def _play_file(self, path):
        self.played.append(path.stem)
        time.sleep(0.01)

    def _speak(self, text):
        self.played.append(f'say:{text}')


def _wait_for(predicate, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_sounds_are_generated_as_valid_wav(tmp_path):
    audio = RecordingAudio(tmp_path)
    audio.start()
    try:
        for name in SOUND_NAMES:
            with wave.open(str(tmp_path / f'{name}.wav'), 'rb') as wav:
                assert wav.getnchannels() == 1
                assert wav.getnframes() > 1000
    finally:
        audio.stop()


def test_siren_loops_only_while_alarm_active(tmp_path):
    audio = RecordingAudio(tmp_path)
    audio.start()
    try:
        audio.set_alarm(True)
        assert _wait_for(lambda: audio.played.count('siren') >= 2)
        audio.set_alarm(False)
        time.sleep(0.4)
        count = audio.played.count('siren')
        time.sleep(0.5)
        assert audio.played.count('siren') == count
    finally:
        audio.stop()


def test_announce_plays_tone_then_speech(tmp_path):
    audio = RecordingAudio(tmp_path, tts=True)
    audio.start()
    try:
        audio.announce('chime', 'Ușa a fost descuiată.')
        assert _wait_for(lambda: len(audio.played) >= 2)
        assert audio.played[:2] == ['chime', 'say:Ușa a fost descuiată.']
    finally:
        audio.stop()


def test_disabled_audio_is_silent_and_api_reports_it(tmp_path):
    with TestClient(create_app(settings=_settings(tmp_path), simulation_mode=True, prefer_synthetic_camera=True)) as client:
        status = client.get('/api/audio').json()
        assert status['enabled'] is False and status['available'] is False
        assert client.post('/api/audio/test', json={'sound': 'chime'}).status_code == 503
        assert client.post('/api/audio/test', json={'sound': 'nope'}).status_code == 422


def test_door_unlock_sos_and_reset_reach_the_speaker(tmp_path, monkeypatch):
    audio = RecordingAudio(tmp_path / 'sounds', tts=True)
    monkeypatch.setattr('backend.main.AudioManager', lambda **kwargs: audio)
    with TestClient(create_app(settings=_settings(tmp_path), simulation_mode=True, prefer_synthetic_camera=True)) as client:
        assert client.post('/api/audio/test', json={'sound': 'ok'}).json()['ok'] is True

        assert client.post('/api/devices/door_lock', json={'state': False}).status_code == 200
        assert _wait_for(lambda: 'chime' in audio.played)
        assert _wait_for(lambda: 'say:Ușa a fost descuiată.' in audio.played)

        assert client.post('/api/sos').status_code == 200
        assert _wait_for(lambda: 'siren' in audio.played)
        assert client.post('/api/alarm/reset').status_code == 200
        assert audio.status()['alarm_siren'] is False

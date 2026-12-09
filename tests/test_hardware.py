"""Unit tests for hardware abstraction and camera simulation."""

from pathlib import Path

import pytest

from hardware.camera import CameraManager
from hardware.sensors import HardwareManager, LOGICAL_DEVICE_IDS


def test_hardware_manager_simulation_sensors_and_devices() -> None:
    hw = HardwareManager(simulation_mode=True)
    try:
        assert hw.is_simulation is True
        sensors = hw.read_sensors()
        assert set(sensors.keys()) == {
            "temperature",
            "humidity",
            "gas_level",
            "motion_detected",
            "door_open",
        }
        devices = hw.get_devices()
        assert tuple(devices.keys()) == LOGICAL_DEVICE_IDS
        assert devices["door_lock"] is True

        updated = hw.set_device("living_light", True)
        assert updated["living_light"] is True

        with pytest.raises(ValueError):
            hw.set_device("gpio_17", True)

        hw.trigger_simulation("temp_spike", 32.0)
        assert hw.read_sensors()["temperature"] >= 30.0

        hw.trigger_simulation("motion", 3.0)
        assert hw.read_sensors()["motion_detected"] is True

        hw.trigger_simulation("reset")
        assert hw.read_sensors()["motion_detected"] is False
    finally:
        hw.close()


def test_camera_manager_synthetic_and_snapshot(tmp_path: Path) -> None:
    cam = CameraManager(snapshot_dir=tmp_path, prefer_synthetic=True)
    cam.start()
    try:
        assert cam.backend_name == "synthetic"
        frame = cam.get_jpeg_frame()
        # JPEG magic bytes
        assert frame.startswith(b"\xff\xd8")

        cam.set_simulated_motion(3.0)
        assert cam.check_motion() is True

        snap = cam.capture_snapshot("test")
        assert snap is not None
        assert snap.startswith("test_") and snap.endswith(".jpg")
        assert (tmp_path / snap).is_file()
    finally:
        cam.stop()

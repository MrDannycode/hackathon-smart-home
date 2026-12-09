"""Hardware abstraction package for Raspberry Pi GPIO/I2C and Camera."""

from hardware.camera import CameraManager
from hardware.sensors import HardwareManager, LOGICAL_DEVICE_IDS

__all__ = ["CameraManager", "HardwareManager", "LOGICAL_DEVICE_IDS"]

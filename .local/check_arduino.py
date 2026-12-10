"""Read-only connection check; never sends actuator commands."""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import serial.tools.list_ports
from hardware.sensors import HardwareManager


class Probe(HardwareManager):
    def __init__(self):
        self.received = []
        super().__init__()

    def _process_arduino_line(self, line):
        accepted = super()._process_arduino_line(line)
        if accepted:
            payload = json.loads(line)
            if "temp" in payload:
                self.received.append((time.monotonic(), payload))
        return accepted


print("PORTS", json.dumps([
    {"port": p.device, "description": p.description}
    for p in serial.tools.list_ports.comports()
]), flush=True)
os.environ["ARDUINO_SERIAL_PORT"] = "COM3"
hw = Probe()
try:
    for sample in range(2):
        time.sleep(4)
        values, connection = hw.get_real_sensor_state()
        print("SAMPLE", json.dumps({"sensors": values, "connection": connection}), flush=True)
    packets = hw.received
    print("TELEMETRY", json.dumps({
        "valid_packets": len(packets),
        "max_gap_seconds": max((b[0] - a[0] for a, b in zip(packets, packets[1:])), default=None),
        "last_packet_fields": sorted(packets[-1][1]) if packets else [],
        "last_climate_valid": {k: packets[-1][1].get(k) for k in ("temp_valid", "hum_valid", "climate_age_ms")} if packets else {},
    }), flush=True)
finally:
    hw.close()

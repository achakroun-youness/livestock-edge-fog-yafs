"""Solar Wearable Livestock Collar Simulator.

Packs compact 25-byte BLE-style binary frames (`!Bffffd`) and streams them
over UDP to the Edge Gateway while injecting controlled anomaly episodes:
  - Geofence breach (> 1.5 km from farm center 30.4000, -9.5000)
  - Fever / heat stress (> 39.5 C)
  - Immobility / distress (sustained activity < 0.05 over >= 3 consecutive samples)
"""

from __future__ import annotations

import logging
import math
import os
import random
import signal
import socket
import struct
import time
from dataclasses import dataclass

FRAME_STRUCT = struct.Struct("!Bffffd")
FARM_LAT = 30.4000
FARM_LON = -9.5000

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [COLLAR-SENSOR] %(levelname)s %(message)s",
)
logger = logging.getLogger("collar-sensor")

_RUNNING = True


def _handle_signal(signum, _frame):
    global _RUNNING
    logger.info("Received signal %s; stopping collar simulator.", signum)
    _RUNNING = False


@dataclass
class CollarState:
    """Maintains per-collar physiological and GPS state across ticks."""

    collar_num: int
    lat: float
    lon: float
    temp: float
    activity: float
    anomaly_mode: str = "normal"
    anomaly_ticks_left: int = 0
    cooldown_ticks: int = 0

    @classmethod
    def create(cls, collar_num: int, rng: random.Random) -> "CollarState":
        lat_jitter = rng.uniform(-0.004, 0.004)
        lon_jitter = rng.uniform(-0.004, 0.004)
        return cls(
            collar_num=collar_num,
            lat=FARM_LAT + lat_jitter,
            lon=FARM_LON + lon_jitter,
            temp=rng.uniform(38.3, 39.0),
            activity=rng.uniform(0.35, 0.75),
        )

    def next_reading(
        self, rng: random.Random, anomaly_prob: float
    ) -> tuple[float, float, float, float]:
        """Advance collar state by one tick and return (lat, lon, temp, activity)."""
        if self.anomaly_ticks_left <= 0:
            if self.anomaly_mode != "normal":
                self.anomaly_mode = "normal"
                # Enforce a healthy grazing window after each anomaly episode
                self.cooldown_ticks = 12
            elif self.cooldown_ticks > 0:
                self.cooldown_ticks -= 1
            elif rng.random() < anomaly_prob:
                self.anomaly_mode = rng.choice(["geofence", "fever", "immobility"])
                # Immobility needs >= 3 consecutive samples to trigger rolling check.
                self.anomaly_ticks_left = (
                    rng.randint(4, 6)
                    if self.anomaly_mode == "immobility"
                    else rng.randint(2, 4)
                )

        if self.anomaly_mode == "geofence":
            # Move ~1.8 to 2.4 km northeast of farm center (~0.018 deg ~ 2.0 km)
            angle = rng.uniform(0.0, 2.0 * math.pi)
            dist_deg = rng.uniform(0.017, 0.023)
            self.lat = FARM_LAT + dist_deg * math.sin(angle)
            self.lon = FARM_LON + dist_deg * math.cos(angle)
            self.temp = rng.uniform(38.4, 39.2)
            self.activity = rng.uniform(0.55, 0.95)
            self.anomaly_ticks_left -= 1
        elif self.anomaly_mode == "fever":
            self.lat = FARM_LAT + rng.uniform(-0.005, 0.005)
            self.lon = FARM_LON + rng.uniform(-0.005, 0.005)
            self.temp = rng.uniform(39.7, 41.0)
            self.activity = rng.uniform(0.10, 0.30)
            self.anomaly_ticks_left -= 1
        elif self.anomaly_mode == "immobility":
            self.lat = self.lat + rng.uniform(-0.00005, 0.00005)
            self.lon = self.lon + rng.uniform(-0.00005, 0.00005)
            self.temp = rng.uniform(38.3, 39.2)
            self.activity = rng.uniform(0.005, 0.030)
            self.anomaly_ticks_left -= 1
        else:
            # Normal grazing drift within ~600m of farm center
            self.lat = max(
                FARM_LAT - 0.008,
                min(FARM_LAT + 0.008, self.lat + rng.uniform(-0.0006, 0.0006)),
            )
            self.lon = max(
                FARM_LON - 0.008,
                min(FARM_LON + 0.008, self.lon + rng.uniform(-0.0006, 0.0006)),
            )
            self.temp = rng.uniform(38.2, 39.1)
            self.activity = rng.uniform(0.25, 0.85)

        return self.lat, self.lon, self.temp, self.activity


def pack_frame(
    collar_num: int,
    lat: float,
    lon: float,
    temp: float,
    activity: float,
    t_sent: float,
) -> bytes:
    """Pack a single collar reading into the 25-byte BLE-style binary frame."""
    return FRAME_STRUCT.pack(collar_num, lat, lon, temp, activity, t_sent)


def resolve_edge_address(host: str, port: int) -> tuple[str, int]:
    """Resolve edge-gateway hostname with retries during container startup."""
    while _RUNNING:
        try:
            ip = socket.gethostbyname(host)
            return ip, port
        except socket.gaierror as exc:
            logger.warning("Waiting for DNS resolution of %s (%s)...", host, exc)
            time.sleep(1.5)
    return host, port


def main() -> None:
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    num_collars = max(1, min(255, int(os.getenv("NUM_COLLARS", "4"))))
    interval_sec = max(0.02, float(os.getenv("SEND_INTERVAL_SEC", "1.0")))
    edge_host = os.getenv("EDGE_HOST", "edge-gateway")
    edge_port = int(os.getenv("EDGE_PORT", "5005"))
    anomaly_prob = max(0.0, min(1.0, float(os.getenv("ANOMALY_PROB", "0.015"))))
    seed = int(os.getenv("SEED", "42"))

    rng = random.Random(seed)
    collars = [CollarState.create(i + 1, rng) for i in range(num_collars)]
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    target = resolve_edge_address(edge_host, edge_port)
    logger.info(
        "Started %d simulated solar collars -> %s:%d (interval=%.2fs, anomaly_prob=%.2f, frame=%dB)",
        num_collars,
        target[0],
        target[1],
        interval_sec,
        anomaly_prob,
        FRAME_STRUCT.size,
    )

    cycle = 0
    try:
        while _RUNNING:
            tick_start = time.perf_counter()
            for collar in collars:
                if not _RUNNING:
                    break
                lat, lon, temp, activity = collar.next_reading(rng, anomaly_prob)
                frame = pack_frame(
                    collar.collar_num, lat, lon, temp, activity, time.time()
                )
                try:
                    sock.sendto(frame, target)
                except OSError as exc:
                    logger.warning("UDP send failed (%s); re-resolving host.", exc)
                    target = resolve_edge_address(edge_host, edge_port)

            cycle += 1
            if cycle % 10 == 0:
                logger.info(
                    "Sent %d frames across %d collars (total=%d).",
                    num_collars,
                    num_collars,
                    cycle * num_collars,
                )

            elapsed = time.perf_counter() - tick_start
            sleep_for = interval_sec - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)
    finally:
        sock.close()
        logger.info("Collar simulator shut down cleanly.")


if __name__ == "__main__":
    main()

"""Edge Gateway Service Entrypoint.

Receives 25-byte BLE-style UDP datagrams from simulated collars, executes
`EdgeDecisionEngine` rule evaluation + timing, and routes telemetry/alerts
to Mosquitto via `MqttPublisher`.
"""

from __future__ import annotations

import logging
import os
import signal
import socket

from decision import EdgeDecisionEngine
from publisher import MqttPublisher

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [EDGE-GATEWAY] %(levelname)s %(message)s",
)
logger = logging.getLogger("edge-gateway")

_RUNNING = True


def _handle_signal(signum, _frame):
    global _RUNNING
    logger.info("Received signal %s; shutting down Edge Gateway.", signum)
    _RUNNING = False


def main() -> None:
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    udp_host = os.getenv("UDP_HOST", "0.0.0.0")
    udp_port = int(os.getenv("UDP_PORT", "5005"))
    mqtt_host = os.getenv("MQTT_HOST", "fog-farm-hub")
    mqtt_port = int(os.getenv("MQTT_PORT", "1883"))

    engine = EdgeDecisionEngine(
        farm_lat=float(os.getenv("FARM_LAT", "30.4000")),
        farm_lon=float(os.getenv("FARM_LON", "-9.5000")),
        safe_radius_km=float(os.getenv("SAFE_RADIUS_KM", "1.5")),
        fever_temp_c=float(os.getenv("FEVER_TEMP_C", "39.5")),
        immobility_avg_threshold=float(os.getenv("IMMOBILITY_AVG_THRESHOLD", "0.05")),
        immobility_min_samples=int(os.getenv("IMMOBILITY_MIN_SAMPLES", "3")),
        history_window=int(os.getenv("HISTORY_WINDOW", "5")),
        scoring_iterations=int(os.getenv("SCORING_ITERATIONS", "400")),
    )

    publisher = MqttPublisher(host=mqtt_host, port=mqtt_port)
    publisher.connect()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((udp_host, udp_port))
    sock.settimeout(1.0)
    logger.info("Listening for collar UDP frames on %s:%d", udp_host, udp_port)

    processed = 0
    alert_count = 0
    try:
        while _RUNNING:
            try:
                data, _addr = sock.recvfrom(1024)
            except socket.timeout:
                continue

            try:
                record = engine.process_frame(data)
            except ValueError as exc:
                logger.warning("Dropped malformed frame: %s", exc)
                continue

            telem_bytes = publisher.publish_telemetry(record)
            processed += 1

            if record["is_alert"]:
                alert_bytes = publisher.publish_alert(record)
                alert_count += 1
                logger.info(
                    "ALERT %s [%s] rules=%s temp=%.2f dist=%.2fkm avg_act=%.3f edge=%.3fms (%dB)",
                    record["collar_id"],
                    record["severity"],
                    ",".join(record["alerts"]),
                    record["temp"],
                    record["distance_km"],
                    record["avg_activity"],
                    record["edge_proc_ms"],
                    alert_bytes,
                )
            elif processed % 20 == 0:
                logger.info(
                    "Processed %d frames (%d alerts), last=%s edge=%.3fms (%dB)",
                    processed,
                    alert_count,
                    record["collar_id"],
                    record["edge_proc_ms"],
                    telem_bytes,
                )
    finally:
        sock.close()
        publisher.close()
        logger.info("Edge Gateway stopped cleanly.")


if __name__ == "__main__":
    main()

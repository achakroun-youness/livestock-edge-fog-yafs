"""MQTT Publisher for the Edge Gateway.

Publishes all processed telemetry to `farm/collars/telemetry` (QoS 0) and
urgent anomaly events to `farm/collars/alerts` (QoS 1).
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import paho.mqtt.client as mqtt

TELEMETRY_TOPIC = "farm/collars/telemetry"
ALERTS_TOPIC = "farm/collars/alerts"

logger = logging.getLogger("edge-gateway.publisher")


class MqttPublisher:
    """Thread-safe MQTT publisher with startup connection retries."""

    def __init__(
        self,
        host: str = "fog-farm-hub",
        port: int = 1883,
        client_id: str = "livestock-edge-gateway",
    ) -> None:
        self.host = host
        self.port = port
        self._connected = False
        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
        )
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect

    def _on_connect(self, _client, _userdata, _flags, reason_code, _properties=None):
        self._connected = not reason_code.is_failure
        if self._connected:
            logger.info("Connected to MQTT broker at %s:%d", self.host, self.port)
        else:
            logger.warning("MQTT connection failed: %s", reason_code)

    def _on_disconnect(
        self, _client, _userdata, _flags, reason_code, _properties=None
    ):
        self._connected = False
        logger.warning("Disconnected from MQTT broker (%s)", reason_code)

    def connect(self, retry_delay: float = 2.0) -> None:
        """Connect to the MQTT broker, retrying until available."""
        while True:
            try:
                self._client.connect(self.host, self.port, keepalive=60)
                self._client.loop_start()
                deadline = time.time() + 5.0
                while not self._connected and time.time() < deadline:
                    time.sleep(0.1)
                return
            except OSError as exc:
                logger.warning(
                    "MQTT broker %s:%d unreachable (%s); retrying in %.1fs...",
                    self.host,
                    self.port,
                    exc,
                    retry_delay,
                )
                time.sleep(retry_delay)

    def _publish_json(self, topic: str, payload: dict[str, Any], qos: int) -> int:
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        info = self._client.publish(topic, payload=encoded, qos=qos)
        if qos > 0:
            info.wait_for_publish(timeout=2.0)
        return len(encoded)

    def publish_telemetry(self, record: dict[str, Any]) -> int:
        """Publish telemetry reading with QoS 0 and return payload byte length."""
        return self._publish_json(TELEMETRY_TOPIC, record, qos=0)

    def publish_alert(self, record: dict[str, Any]) -> int:
        """Publish urgent alert event with QoS 1 and return payload byte length."""
        return self._publish_json(ALERTS_TOPIC, record, qos=1)

    def close(self) -> None:
        """Stop MQTT network loop and disconnect gracefully."""
        try:
            self._client.loop_stop()
            self._client.disconnect()
        except Exception:
            pass

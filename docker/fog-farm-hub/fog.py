"""Fog Farm Hub Service (100% Real-Time Event-Driven Alerts).

Responsibilities:
  1. Subscribes to MQTT topics `farm/collars/telemetry` (QoS 0) and `farm/collars/alerts` (QoS 1).
  2. Measures `fog_proc_ms` and persists telemetry + alerts in SQLite (`/data/fog_farm.db`).
  3. Pushes critical/warning alerts in real time to connected dashboards via Server-Sent Events (`/api/alerts/stream`).
  4. Serves the local farm dashboard (`GET /`) and Alert/Telemetry REST APIs.
  5. Periodically batches unsynced records, POSTs them to `cloud-analytics`, and prunes old synced rows.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import signal
import threading
import time
import uuid
from typing import Any

import paho.mqtt.client as mqtt
import requests
from flask import Flask, Response, jsonify, render_template, request
from waitress import serve

from db import FogDatabase

TELEMETRY_TOPIC = "farm/collars/telemetry"
ALERTS_TOPIC = "farm/collars/alerts"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [FOG-FARM-HUB] %(levelname)s %(message)s",
)
logger = logging.getLogger("fog-farm-hub")


class AlertBroadcaster:
    """Thread-safe pub/sub queue pushing real-time alerts to SSE dashboard clients."""

    def __init__(self, max_queue_size: int = 100) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._max_queue_size = max_queue_size

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=self._max_queue_size)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def publish(self, alert_event: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(alert_event)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(alert_event)
                except queue.Empty:
                    pass


def create_app(
    db: FogDatabase,
    broadcaster: AlertBroadcaster,
    uploader: CloudBatchUploader | None = None,
) -> Flask:
    app = Flask(__name__, template_folder="templates")

    @app.get("/")
    def index():
        return render_template("dashboard.html")

    @app.get("/api/health")
    def api_health():
        cloud_link = (
            uploader.get_link_status()
            if uploader is not None
            else {"status": "CONNECTING", "last_sync_at": None}
        )
        return jsonify(
            {"status": "ok", "stats": db.get_stats(), "cloud_link": cloud_link}
        )

    @app.get("/api/telemetry")
    def api_telemetry():
        limit = min(500, max(1, int(request.args.get("limit", 50))))
        return jsonify({"telemetry": db.get_recent_telemetry(limit=limit)})

    @app.get("/api/alerts")
    def api_alerts():
        status = request.args.get("status", "active")
        limit = min(500, max(1, int(request.args.get("limit", 100))))
        return jsonify({"alerts": db.get_alerts(status=status, limit=limit)})

    @app.get("/api/alerts/stream")
    def api_alerts_stream():
        """Server-Sent Events endpoint streaming new urgent alerts in real time."""
        client_queue = broadcaster.subscribe()

        def event_stream():
            try:
                yield "event: connected\ndata: {\"status\":\"live\"}\n\n"
                while True:
                    try:
                        event = client_queue.get(timeout=15.0)
                        yield f"event: alert\ndata: {json.dumps(event)}\n\n"
                    except queue.Empty:
                        yield ": keepalive\n\n"
            finally:
                broadcaster.unsubscribe(client_queue)

        return Response(
            event_stream(),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/alerts/ack")
    def api_ack_alerts():
        body = request.get_json(silent=True) or {}
        alert_id = body.get("alert_id")
        collar_id = body.get("collar_id")
        ack_all = bool(body.get("ack_all", False))
        operator = str(body.get("by", "operator"))

        if alert_id is not None:
            alert_id = int(alert_id)
        updated = db.acknowledge_alerts(
            alert_id=alert_id,
            collar_id=collar_id,
            ack_all=ack_all,
            by=operator,
        )
        return jsonify({"acknowledged_count": updated})

    return app


class FogMqttIngestor:
    """Subscribes to Edge telemetry/alerts over MQTT and persists + pushes alerts in real time."""

    def __init__(
        self,
        db: FogDatabase,
        broadcaster: AlertBroadcaster,
        host: str,
        port: int,
    ) -> None:
        self.db = db
        self.broadcaster = broadcaster
        self.host = host
        self.port = port
        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id="livestock-fog-farm-hub",
        )
        self._client.on_connect = self._on_connect
        self._client.on_message = self._on_message

    def _on_connect(self, client, _userdata, _flags, reason_code, _properties=None):
        if not reason_code.is_failure:
            client.subscribe([(TELEMETRY_TOPIC, 0), (ALERTS_TOPIC, 1)])
            logger.info(
                "Subscribed to %s (QoS 0) and %s (QoS 1) at %s:%d",
                TELEMETRY_TOPIC,
                ALERTS_TOPIC,
                self.host,
                self.port,
            )
        else:
            logger.warning("MQTT connection failed: %s", reason_code)

    def _on_message(self, _client, _userdata, msg):
        t0 = time.perf_counter()
        try:
            record = json.loads(msg.payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning("Invalid MQTT payload on %s: %s", msg.topic, exc)
            return

        collar_id = str(record.get("collar_id", "UNKNOWN"))
        if not collar_id.startswith("COW-"):
            return

        if msg.topic == ALERTS_TOPIC:
            now = time.time()
            alert_id = self.db.insert_alert(record, fog_proc_ms=0.0, created_at=now)
            fog_proc_ms = round((time.perf_counter() - t0) * 1000.0, 4)
            with self.db._lock:
                with self.db._connect() as conn:
                    conn.execute(
                        "UPDATE alerts SET fog_proc_ms = ? WHERE id = ?",
                        (fog_proc_ms, alert_id),
                    )
            self.broadcaster.publish(
                {
                    "id": alert_id,
                    "collar_id": collar_id,
                    "alert_types": ",".join(record.get("alerts", [])) or "ANOMALY",
                    "severity": record.get("severity", "WARNING"),
                    "temp": float(record["temp"]),
                    "distance_km": float(record["distance_km"]),
                    "avg_activity": float(
                        record.get("avg_activity", record.get("activity", 0.0))
                    ),
                    "edge_proc_ms": float(record.get("edge_proc_ms", 0.0)),
                    "fog_proc_ms": fog_proc_ms,
                    "created_at": now,
                }
            )
            logger.info(
                "REALTIME ALERT #%d %s [%s] edge=%.3fms fog=%.3fms",
                alert_id,
                collar_id,
                ",".join(record.get("alerts", [])),
                float(record.get("edge_proc_ms", 0.0)),
                fog_proc_ms,
            )
        else:
            row_id = self.db.insert_telemetry(record, fog_proc_ms=0.0)
            total_fog_ms = round((time.perf_counter() - t0) * 1000.0, 4)
            with self.db._lock:
                with self.db._connect() as conn:
                    conn.execute(
                        "UPDATE telemetry SET fog_proc_ms = ? WHERE id = ?",
                        (total_fog_ms, row_id),
                    )

    def start(self) -> None:
        while True:
            try:
                self._client.connect(self.host, self.port, keepalive=60)
                self._client.loop_start()
                return
            except OSError as exc:
                logger.warning(
                    "Waiting for MQTT broker %s:%d (%s)...",
                    self.host,
                    self.port,
                    exc,
                )
                time.sleep(2.0)

    def stop(self) -> None:
        try:
            self._client.loop_stop()
            self._client.disconnect()
        except Exception:
            pass


class CloudBatchUploader:
    """Periodically batches unsynced Fog records, POSTs to Cloud, and prunes synced SQLite rows."""

    def __init__(
        self,
        db: FogDatabase,
        cloud_url: str,
        interval_sec: float = 5.0,
        batch_max_size: int = 50,
        retention_sec: float = 3600.0,
        max_rows: int = 10000,
    ) -> None:
        self.db = db
        self.cloud_url = cloud_url
        self.interval_sec = max(1.0, interval_sec)
        self.batch_max_size = max(1, batch_max_size)
        self.retention_sec = float(retention_sec)
        self.max_rows = int(max_rows)
        self._status_lock = threading.Lock()
        self._cloud_status = "CONNECTING"
        self._last_sync_at: float | None = None
        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name="fog-cloud-uploader", daemon=True
        )

    def get_link_status(self) -> dict[str, Any]:
        with self._status_lock:
            return {
                "status": self._cloud_status,
                "last_sync_at": self._last_sync_at,
            }

    def start(self) -> None:
        self._thread.start()
        logger.info(
            "Started CloudBatchUploader -> %s (every %.1fs, max_batch=%d)",
            self.cloud_url,
            self.interval_sec,
            self.batch_max_size,
        )

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def flush_once(self) -> bool:
        records = self.db.fetch_unsynced_telemetry(limit=self.batch_max_size)
        if not records:
            return False

        payload = {
            "batch_id": str(uuid.uuid4())[:8],
            "sent_at": time.time(),
            "fog_node": "fog-farm-hub",
            "records": records,
        }
        try:
            resp = requests.post(self.cloud_url, json=payload, timeout=5.0)
            if resp.status_code == 200:
                self.db.mark_telemetry_synced([int(r["id"]) for r in records])
                self.db.prune_old_telemetry(
                    retention_sec=self.retention_sec,
                    max_rows=self.max_rows,
                )
                with self._status_lock:
                    self._cloud_status = "ONLINE"
                    self._last_sync_at = time.time()
                logger.info(
                    "Uploaded batch %s (%d records) -> Cloud HTTP 200",
                    payload["batch_id"],
                    len(records),
                )
                return True
            with self._status_lock:
                self._cloud_status = "OFFLINE"
            logger.warning(
                "Cloud upload returned HTTP %d: %s", resp.status_code, resp.text[:200]
            )
        except requests.RequestException as exc:
            with self._status_lock:
                self._cloud_status = "OFFLINE"
            logger.warning("Cloud upload failed (%s); buffering locally.", exc)
        return False

    def _loop(self) -> None:
        while not self._stop_event.wait(self.interval_sec):
            self.flush_once()


def main() -> None:
    db_path = os.getenv("DB_PATH", "/data/fog_farm.db")
    mqtt_host = os.getenv("MQTT_HOST", "127.0.0.1")
    mqtt_port = int(os.getenv("MQTT_PORT", "1883"))
    cloud_url = os.getenv("CLOUD_URL", "http://cloud-analytics:5002/ingest")
    batch_interval = float(os.getenv("BATCH_INTERVAL_SEC", "5"))
    batch_max_size = int(os.getenv("BATCH_MAX_SIZE", "50"))
    retention_sec = float(os.getenv("RETENTION_SECONDS", "3600"))
    max_rows = int(os.getenv("MAX_TELEMETRY_ROWS", "10000"))
    http_port = int(os.getenv("HTTP_PORT", "8000"))

    db = FogDatabase(db_path)
    broadcaster = AlertBroadcaster()
    ingestor = FogMqttIngestor(db, broadcaster=broadcaster, host=mqtt_host, port=mqtt_port)
    uploader = CloudBatchUploader(
        db,
        cloud_url=cloud_url,
        interval_sec=batch_interval,
        batch_max_size=batch_max_size,
        retention_sec=retention_sec,
        max_rows=max_rows,
    )

    def _shutdown(signum, _frame):
        logger.info("Received signal %s; stopping Fog Farm Hub.", signum)
        uploader.stop()
        ingestor.stop()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    ingestor.start()
    uploader.start()

    app = create_app(db=db, broadcaster=broadcaster, uploader=uploader)
    logger.info("Serving Fog Farm Hub real-time dashboard & SSE API on 0.0.0.0:%d", http_port)
    serve(app, host="0.0.0.0", port=http_port, threads=8)


if __name__ == "__main__":
    main()

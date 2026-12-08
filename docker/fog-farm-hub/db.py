"""SQLite persistence layer for the Fog Farm Hub.

Stores incoming collar telemetry and real-time alerts under `/data/fog_farm.db`,
and prunes synced telemetry rows automatically after Cloud batch uploads.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any


class FogDatabase:
    """Thread-safe SQLite wrapper using WAL mode for concurrent MQTT + HTTP access."""

    def __init__(self, db_path: str = "/data/fog_farm.db") -> None:
        self.db_path = db_path
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self.init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def init_db(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS telemetry (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        collar_id TEXT NOT NULL,
                        lat REAL NOT NULL,
                        lon REAL NOT NULL,
                        temp REAL NOT NULL,
                        activity REAL NOT NULL,
                        avg_activity REAL NOT NULL,
                        distance_km REAL NOT NULL,
                        risk_score REAL NOT NULL,
                        alerts_json TEXT NOT NULL,
                        is_alert INTEGER NOT NULL,
                        severity TEXT NOT NULL,
                        t_sent REAL NOT NULL,
                        edge_proc_ms REAL NOT NULL,
                        fog_proc_ms REAL NOT NULL,
                        raw_frame_bytes INTEGER NOT NULL,
                        received_at REAL NOT NULL,
                        cloud_synced INTEGER NOT NULL DEFAULT 0
                    );

                    CREATE INDEX IF NOT EXISTS idx_telemetry_received
                        ON telemetry(received_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_telemetry_synced
                        ON telemetry(cloud_synced, received_at);

                    CREATE TABLE IF NOT EXISTS alerts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        collar_id TEXT NOT NULL,
                        alert_types TEXT NOT NULL,
                        severity TEXT NOT NULL,
                        temp REAL NOT NULL,
                        distance_km REAL NOT NULL,
                        avg_activity REAL NOT NULL,
                        risk_score REAL NOT NULL,
                        edge_proc_ms REAL NOT NULL,
                        fog_proc_ms REAL NOT NULL,
                        occurrences INTEGER NOT NULL DEFAULT 1,
                        created_at REAL NOT NULL,
                        updated_at REAL,
                        acknowledged INTEGER NOT NULL DEFAULT 0,
                        acknowledged_at REAL,
                        acknowledged_by TEXT
                    );

                    CREATE INDEX IF NOT EXISTS idx_alerts_status
                        ON alerts(acknowledged, created_at DESC);
                    """
                )
                cols = {
                    row["name"]
                    for row in conn.execute("PRAGMA table_info(alerts)").fetchall()
                }
                if "occurrences" not in cols:
                    conn.execute(
                        "ALTER TABLE alerts ADD COLUMN occurrences INTEGER NOT NULL DEFAULT 1"
                    )
                if "updated_at" not in cols:
                    conn.execute("ALTER TABLE alerts ADD COLUMN updated_at REAL")

    def insert_telemetry(
        self,
        record: dict[str, Any],
        fog_proc_ms: float,
        received_at: float | None = None,
    ) -> int:
        now = received_at if received_at is not None else time.time()
        alerts_json = json.dumps(record.get("alerts", []))
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO telemetry (
                        collar_id, lat, lon, temp, activity, avg_activity,
                        distance_km, risk_score, alerts_json, is_alert, severity,
                        t_sent, edge_proc_ms, fog_proc_ms, raw_frame_bytes, received_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["collar_id"],
                        float(record["lat"]),
                        float(record["lon"]),
                        float(record["temp"]),
                        float(record["activity"]),
                        float(
                            record["avg_activity"]
                            if record.get("avg_activity") is not None
                            else record.get("activity", 0.0)
                        ),
                        float(record["distance_km"]),
                        float(record.get("risk_score", 0.0)),
                        alerts_json,
                        1 if record.get("is_alert") else 0,
                        record.get("severity", "NORMAL"),
                        float(record.get("t_sent", now)),
                        float(record.get("edge_proc_ms", 0.0)),
                        float(fog_proc_ms),
                        int(record.get("raw_frame_bytes", 25)),
                        now,
                    ),
                )
                return int(cur.lastrowid)

    def insert_alert(
        self,
        record: dict[str, Any],
        fog_proc_ms: float,
        created_at: float | None = None,
    ) -> int:
        now = created_at if created_at is not None else time.time()
        alert_types = ",".join(record.get("alerts", [])) or "ANOMALY"
        collar_id = record["collar_id"]
        severity = record.get("severity", "WARNING")
        temp = float(record["temp"])
        distance_km = float(record["distance_km"])
        avg_activity = float(
            record["avg_activity"]
            if record.get("avg_activity") is not None
            else record.get("activity", 0.0)
        )
        risk_score = float(record.get("risk_score", 0.0))
        edge_proc_ms = float(record.get("edge_proc_ms", 0.0))

        with self._lock:
            with self._connect() as conn:
                existing = conn.execute(
                    """
                    SELECT id FROM alerts
                    WHERE collar_id = ? AND alert_types = ? AND acknowledged = 0
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (collar_id, alert_types),
                ).fetchone()

                if existing is not None:
                    alert_id = int(existing["id"])
                    conn.execute(
                        """
                        UPDATE alerts
                        SET severity = ?, temp = ?, distance_km = ?, avg_activity = ?,
                            risk_score = ?, edge_proc_ms = ?, fog_proc_ms = ?,
                            occurrences = occurrences + 1, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            severity,
                            temp,
                            distance_km,
                            avg_activity,
                            risk_score,
                            edge_proc_ms,
                            float(fog_proc_ms),
                            now,
                            alert_id,
                        ),
                    )
                    return alert_id

                cur = conn.execute(
                    """
                    INSERT INTO alerts (
                        collar_id, alert_types, severity, temp, distance_km,
                        avg_activity, risk_score, edge_proc_ms, fog_proc_ms,
                        occurrences, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        collar_id,
                        alert_types,
                        severity,
                        temp,
                        distance_km,
                        avg_activity,
                        risk_score,
                        edge_proc_ms,
                        float(fog_proc_ms),
                        now,
                        now,
                    ),
                )
                return int(cur.lastrowid)

    def get_recent_telemetry(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT id, collar_id, lat, lon, temp, activity, avg_activity,
                           distance_km, risk_score, alerts_json, is_alert, severity,
                           t_sent, edge_proc_ms, fog_proc_ms, raw_frame_bytes,
                           received_at, cloud_synced
                    FROM telemetry
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                results = []
                for row in rows:
                    item = dict(row)
                    item["alerts"] = json.loads(item.pop("alerts_json"))
                    item["is_alert"] = bool(item["is_alert"])
                    item["cloud_synced"] = bool(item["cloud_synced"])
                    results.append(item)
                return results

    def get_alerts(
        self, status: str = "active", limit: int = 100
    ) -> list[dict[str, Any]]:
        where_clause = ""
        if status == "active":
            where_clause = "WHERE acknowledged = 0"
        elif status == "acknowledged":
            where_clause = "WHERE acknowledged = 1"

        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    f"""
                    SELECT id, collar_id, alert_types, severity, temp, distance_km,
                           avg_activity, risk_score, edge_proc_ms, fog_proc_ms,
                           occurrences, created_at, updated_at,
                           acknowledged, acknowledged_at, acknowledged_by
                    FROM alerts
                    {where_clause}
                    ORDER BY COALESCE(updated_at, created_at) DESC, id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                results = []
                for row in rows:
                    item = dict(row)
                    item["acknowledged"] = bool(item["acknowledged"])
                    results.append(item)
                return results

    def acknowledge_alerts(
        self,
        alert_id: int | None = None,
        collar_id: str | None = None,
        ack_all: bool = False,
        by: str = "operator",
    ) -> int:
        now = time.time()
        with self._lock:
            with self._connect() as conn:
                if alert_id is not None:
                    cur = conn.execute(
                        """
                        UPDATE alerts
                        SET acknowledged = 1, acknowledged_at = ?, acknowledged_by = ?
                        WHERE id = ? AND acknowledged = 0
                        """,
                        (now, by, alert_id),
                    )
                elif collar_id is not None:
                    cur = conn.execute(
                        """
                        UPDATE alerts
                        SET acknowledged = 1, acknowledged_at = ?, acknowledged_by = ?
                        WHERE collar_id = ? AND acknowledged = 0
                        """,
                        (now, by, collar_id),
                    )
                elif ack_all:
                    cur = conn.execute(
                        """
                        UPDATE alerts
                        SET acknowledged = 1, acknowledged_at = ?, acknowledged_by = ?
                        WHERE acknowledged = 0
                        """,
                        (now, by),
                    )
                else:
                    return 0
                return cur.rowcount

    def fetch_unsynced_telemetry(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT id, collar_id, lat, lon, temp, activity, avg_activity,
                           distance_km, risk_score, alerts_json, is_alert, severity,
                           t_sent, edge_proc_ms, fog_proc_ms, raw_frame_bytes, received_at
                    FROM telemetry
                    WHERE cloud_synced = 0
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                results = []
                for row in rows:
                    item = dict(row)
                    item["alerts"] = json.loads(item.pop("alerts_json"))
                    item["is_alert"] = bool(item["is_alert"])
                    results.append(item)
                return results

    def mark_telemetry_synced(self, row_ids: list[int]) -> int:
        if not row_ids:
            return 0
        placeholders = ",".join("?" for _ in row_ids)
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    f"UPDATE telemetry SET cloud_synced = 1 WHERE id IN ({placeholders})",
                    row_ids,
                )
                return cur.rowcount

    def prune_old_telemetry(
        self,
        retention_sec: float = 3600.0,
        max_rows: int = 10000,
        now: float | None = None,
    ) -> int:
        """Delete synced telemetry older than retention_sec or beyond max_rows cap."""
        ref_now = now if now is not None else time.time()
        cutoff = ref_now - retention_sec
        deleted = 0
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    DELETE FROM telemetry
                    WHERE cloud_synced = 1 AND received_at < ?
                    """,
                    (cutoff,),
                )
                deleted += cur.rowcount

                count_row = conn.execute("SELECT COUNT(*) AS cnt FROM telemetry").fetchone()
                total = int(count_row["cnt"]) if count_row else 0
                if total > max_rows:
                    excess = total - max_rows
                    cur2 = conn.execute(
                        """
                        DELETE FROM telemetry
                        WHERE id IN (
                            SELECT id FROM telemetry
                            WHERE cloud_synced = 1
                            ORDER BY id ASC
                            LIMIT ?
                        )
                        """,
                        (excess,),
                    )
                    deleted += cur2.rowcount
        return deleted

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                t_row = conn.execute(
                    """
                    SELECT COUNT(*) AS total_telemetry,
                           COUNT(DISTINCT collar_id) AS unique_collars,
                           AVG(edge_proc_ms) AS avg_edge_ms,
                           AVG(fog_proc_ms) AS avg_fog_ms,
                           SUM(CASE WHEN cloud_synced = 0 THEN 1 ELSE 0 END) AS unsynced_count
                    FROM telemetry
                    """
                ).fetchone()
                a_row = conn.execute(
                    """
                    SELECT SUM(CASE WHEN acknowledged = 0 THEN 1 ELSE 0 END) AS active_alerts,
                           SUM(CASE WHEN acknowledged = 0 AND severity = 'CRITICAL' THEN 1 ELSE 0 END) AS active_critical
                    FROM alerts
                    """
                ).fetchone()
                return {
                    "total_telemetry": int(t_row["total_telemetry"] or 0),
                    "unique_collars": int(t_row["unique_collars"] or 0),
                    "avg_edge_ms": round(float(t_row["avg_edge_ms"] or 0.0), 3),
                    "avg_fog_ms": round(float(t_row["avg_fog_ms"] or 0.0), 3),
                    "unsynced_count": int(t_row["unsynced_count"] or 0),
                    "active_alerts": int(a_row["active_alerts"] or 0),
                    "active_critical": int(a_row["active_critical"] or 0),
                }

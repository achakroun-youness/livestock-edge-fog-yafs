"""Cloud Herd Analytics Engine.

Processes Fog batches, executes heavier deterministic herd-level analytics,
maintains live herd/batch summary state for the Cloud Analytics Hub UI,
and appends structured rows atomically to `/results/metrics.csv`.
"""

from __future__ import annotations

import csv
import math
import os
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any

CSV_COLUMNS = [
    "timestamp_utc",
    "batch_id",
    "batch_size",
    "collar_id",
    "is_alert",
    "alerts",
    "temp",
    "activity",
    "distance_km",
    "risk_score",
    "edge_proc_ms",
    "fog_proc_ms",
    "cloud_proc_ms",
    "cloud_proc_per_record_ms",
    "end_to_end_ms",
    "payload_bytes",
    "raw_frame_bytes",
]


class CloudAnalyticsEngine:
    """Thread-safe Cloud analytics processor, CSV metrics logger, and Hub summary store."""

    def __init__(
        self,
        results_csv: str = "/results/metrics.csv",
        work_iterations: int = 2500,
        fog_timeout_sec: float = 15.0,
    ) -> None:
        self.results_csv = results_csv
        self.work_iterations = max(1, int(work_iterations))
        self.fog_timeout_sec = max(1.0, float(fog_timeout_sec))
        self._lock = threading.RLock()

        # In-memory aggregates for the Cloud Analytics Hub dashboard
        self._total_records = 0
        self._seen_batches: set[str] = set()
        self._alert_records = 0
        self._sum_edge_ms = 0.0
        self._sum_fog_ms = 0.0
        self._sum_cloud_batch_ms = 0.0
        self._batch_count_for_avg = 0
        self._sum_e2e_ms = 0.0
        self._sum_payload_bytes = 0
        self._recent_batches: deque[dict[str, Any]] = deque(maxlen=25)
        self._cow_stats: dict[str, dict[str, Any]] = {}
        self._last_fog_seen_ts: float | None = None
        self._last_fog_node = "fog-farm-hub"
        self._live_ingest_events: deque[tuple[float, int]] = deque(maxlen=500)
        self._alert_type_counts: dict[str, int] = {
            "GEOFENCE_BREACH": 0,
            "FEVER_HEAT_STRESS": 0,
            "IMMOBILITY_DISTRESS": 0,
        }

        parent = os.path.dirname(results_csv)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._ensure_header()
        self._seed_from_existing_csv()

    def _ensure_header(self) -> None:
        with self._lock:
            if not os.path.exists(self.results_csv) or os.path.getsize(self.results_csv) == 0:
                with open(self.results_csv, "w", newline="", encoding="utf-8") as fh:
                    writer = csv.writer(fh)
                    writer.writerow(CSV_COLUMNS)

    def _update_cow_agg(
        self,
        collar_id: str,
        is_alert: bool,
        temp: float,
        activity: float,
        distance_km: float,
    ) -> None:
        entry = self._cow_stats.get(collar_id)
        if entry is None:
            entry = {
                "collar_id": collar_id,
                "readings": 0,
                "alerts": 0,
                "sum_temp": 0.0,
                "max_temp": temp,
                "sum_activity": 0.0,
                "max_distance_km": distance_km,
            }
            self._cow_stats[collar_id] = entry
        entry["readings"] += 1
        if is_alert:
            entry["alerts"] += 1
        entry["sum_temp"] += temp
        if temp > entry["max_temp"]:
            entry["max_temp"] = temp
        entry["sum_activity"] += activity
        if distance_km > entry["max_distance_km"]:
            entry["max_distance_km"] = distance_km

    def _seed_from_existing_csv(self) -> None:
        """Warm up Cloud Hub stats from existing metrics.csv on container restart."""
        if not os.path.exists(self.results_csv):
            return
        with self._lock:
            try:
                with open(self.results_csv, "r", encoding="utf-8") as fh:
                    reader = csv.DictReader(fh)
                    batch_acc: dict[str, dict[str, Any]] = {}
                    for row in reader:
                        cid = row.get("collar_id", "UNKNOWN")
                        bid = row.get("batch_id", "unknown")
                        is_alert = int(float(row.get("is_alert", 0))) == 1
                        temp = float(row.get("temp", 0.0))
                        act = float(row.get("activity", 0.0))
                        dist = float(row.get("distance_km", 0.0))
                        edge_ms = float(row.get("edge_proc_ms", 0.0))
                        fog_ms = float(row.get("fog_proc_ms", 0.0))
                        cloud_ms = float(row.get("cloud_proc_ms", 0.0))
                        e2e_ms = float(row.get("end_to_end_ms", 0.0))
                        p_bytes = int(float(row.get("payload_bytes", 0)))
                        b_size = int(float(row.get("batch_size", 1)))

                        self._total_records += 1
                        if is_alert:
                            self._alert_records += 1
                            for code in str(row.get("alerts", "")).split(";"):
                                code = code.strip()
                                if code in self._alert_type_counts:
                                    self._alert_type_counts[code] += 1
                        self._sum_edge_ms += edge_ms
                        self._sum_fog_ms += fog_ms
                        self._sum_e2e_ms += e2e_ms
                        self._update_cow_agg(cid, is_alert, temp, act, dist)

                        if bid not in self._seen_batches:
                            self._seen_batches.add(bid)
                            self._sum_cloud_batch_ms += cloud_ms
                            self._batch_count_for_avg += 1
                            self._sum_payload_bytes += p_bytes

                        b = batch_acc.get(bid)
                        if b is None:
                            b = {
                                "batch_id": bid,
                                "timestamp_utc": row.get("timestamp_utc", ""),
                                "batch_size": b_size,
                                "alert_records": 0,
                                "payload_bytes": p_bytes,
                                "cloud_proc_ms": round(cloud_ms, 2),
                                "sum_temp": 0.0,
                                "count": 0,
                            }
                            batch_acc[bid] = b
                        if is_alert:
                            b["alert_records"] += 1
                        b["sum_temp"] += temp
                        b["count"] += 1

                    for b in list(batch_acc.values())[-25:]:
                        cnt = max(1, b.pop("count"))
                        sum_t = b.pop("sum_temp")
                        b["mean_temp"] = round(sum_t / cnt, 2)
                        self._recent_batches.appendleft(b)
            except (OSError, ValueError, KeyError):
                pass

    def _run_herd_analytics(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        """Execute deterministic herd-wide spatial/physiological analytics."""
        n = len(records)
        mean_lat = sum(float(r.get("lat", 30.4)) for r in records) / n
        mean_lon = sum(float(r.get("lon", -9.5)) for r in records) / n
        mean_temp = sum(float(r.get("temp", 38.5)) for r in records) / n
        mean_act = sum(float(r.get("activity", 0.5)) for r in records) / n

        per_collar_risk: dict[str, list[float]] = defaultdict(list)
        for rec in records:
            per_collar_risk[str(rec.get("collar_id", "UNKNOWN"))].append(
                float(rec.get("risk_score", 0.0))
            )

        dispersion = 0.0
        for rec in records:
            dlat = float(rec.get("lat", mean_lat)) - mean_lat
            dlon = float(rec.get("lon", mean_lon)) - mean_lon
            dist_term = math.sqrt(dlat * dlat + dlon * dlon)
            temp_term = abs(float(rec.get("temp", mean_temp)) - mean_temp)
            act_term = abs(float(rec.get("activity", mean_act)) - mean_act)
            for idx in range(self.work_iterations):
                dispersion += math.sin(dist_term + idx * 0.001) * math.cos(
                    temp_term + act_term
                )

        alert_records = sum(1 for r in records if r.get("is_alert"))
        return {
            "herd_centroid": (round(mean_lat, 5), round(mean_lon, 5)),
            "mean_temp": round(mean_temp, 2),
            "mean_activity": round(mean_act, 4),
            "alert_records": alert_records,
            "unique_collars": len(per_collar_risk),
            "dispersion_index": round(dispersion / (n * self.work_iterations), 6),
        }

    def process_batch(
        self, payload: dict[str, Any], payload_bytes: int
    ) -> dict[str, Any]:
        """Process a Fog batch, measure timing, update summary, and append to metrics.csv."""
        records = payload.get("records") or []
        if not isinstance(records, list) or not records:
            return {
                "batch_id": payload.get("batch_id", "empty"),
                "processed": 0,
                "cloud_proc_ms": 0.0,
            }

        t0 = time.perf_counter()
        summary = self._run_herd_analytics(records)
        cloud_proc_ms = (time.perf_counter() - t0) * 1000.0
        cloud_per_rec_ms = cloud_proc_ms / len(records)

        t_now = time.time()
        ts_utc = datetime.now(timezone.utc).isoformat()
        batch_id = str(payload.get("batch_id", "unknown"))
        batch_size = len(records)

        rows_to_write: list[list[Any]] = []
        batch_edge_sum = 0.0
        batch_fog_sum = 0.0
        batch_e2e_sum = 0.0
        batch_alerts = 0

        for rec in records:
            t_sent = float(rec.get("t_sent", t_now))
            end_to_end_ms = max(0.0, (t_now - t_sent) * 1000.0)
            alerts_list = rec.get("alerts") or []
            alerts_str = ";".join(str(a) for a in alerts_list) if alerts_list else "NONE"
            is_alert = bool(rec.get("is_alert"))
            temp = float(rec.get("temp", 0.0))
            activity = float(rec.get("activity", 0.0))
            distance_km = float(rec.get("distance_km", 0.0))
            edge_ms = float(rec.get("edge_proc_ms", 0.0))
            fog_ms = float(rec.get("fog_proc_ms", 0.0))

            batch_edge_sum += edge_ms
            batch_fog_sum += fog_ms
            batch_e2e_sum += end_to_end_ms
            if is_alert:
                batch_alerts += 1

            rows_to_write.append(
                [
                    ts_utc,
                    batch_id,
                    batch_size,
                    rec.get("collar_id", "UNKNOWN"),
                    1 if is_alert else 0,
                    alerts_str,
                    round(temp, 2),
                    round(activity, 4),
                    round(distance_km, 4),
                    round(float(rec.get("risk_score", 0.0)), 2),
                    round(edge_ms, 4),
                    round(fog_ms, 4),
                    round(cloud_proc_ms, 4),
                    round(cloud_per_rec_ms, 4),
                    round(end_to_end_ms, 2),
                    int(payload_bytes),
                    int(rec.get("raw_frame_bytes", 25)),
                ]
            )

        with self._lock:
            self._ensure_header()
            with open(self.results_csv, "a", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                writer.writerows(rows_to_write)

            self._total_records += batch_size
            self._seen_batches.add(batch_id)
            self._alert_records += batch_alerts
            self._sum_edge_ms += batch_edge_sum
            self._sum_fog_ms += batch_fog_sum
            self._sum_cloud_batch_ms += cloud_proc_ms
            self._batch_count_for_avg += 1
            self._sum_e2e_ms += batch_e2e_sum
            self._sum_payload_bytes += int(payload_bytes)
            self._last_fog_seen_ts = t_now
            self._last_fog_node = str(payload.get("fog_node", "fog-farm-hub"))
            self._live_ingest_events.append((t_now, batch_size))

            for rec in records:
                for code in rec.get("alerts") or []:
                    code_str = str(code).strip()
                    if code_str in self._alert_type_counts:
                        self._alert_type_counts[code_str] += 1
                self._update_cow_agg(
                    collar_id=str(rec.get("collar_id", "UNKNOWN")),
                    is_alert=bool(rec.get("is_alert")),
                    temp=float(rec.get("temp", 0.0)),
                    activity=float(rec.get("activity", 0.0)),
                    distance_km=float(rec.get("distance_km", 0.0)),
                )

            self._recent_batches.appendleft(
                {
                    "batch_id": batch_id,
                    "timestamp_utc": ts_utc,
                    "batch_size": batch_size,
                    "alert_records": batch_alerts,
                    "payload_bytes": int(payload_bytes),
                    "cloud_proc_ms": round(cloud_proc_ms, 2),
                    "mean_temp": summary["mean_temp"],
                }
            )

        return {
            "batch_id": batch_id,
            "processed": batch_size,
            "cloud_proc_ms": round(cloud_proc_ms, 4),
            "cloud_proc_per_record_ms": round(cloud_per_rec_ms, 4),
            "payload_bytes": int(payload_bytes),
            "herd_summary": summary,
        }

    def get_dashboard_summary(self, now: float | None = None) -> dict[str, Any]:
        """Return aggregated herd, Fog link health, and pipeline metrics for the Cloud Hub."""
        ref_now = now if now is not None else time.time()
        with self._lock:
            n = max(1, self._total_records)
            nb = max(1, self._batch_count_for_avg)
            has_data = self._total_records > 0

            avg_batch_size = round(self._total_records / nb, 1) if has_data else 0.0
            wan_reduction = (
                round((1.0 - (1.0 / avg_batch_size)) * 100.0, 1)
                if avg_batch_size >= 1.0
                else 0.0
            )

            if self._last_fog_seen_ts is None:
                fog_status = "WAITING"
                age_sec: float | None = None
            else:
                age_sec = max(0.0, round(ref_now - self._last_fog_seen_ts, 1))
                if age_sec <= self.fog_timeout_sec:
                    fog_status = "ONLINE"
                elif age_sec <= self.fog_timeout_sec * 2.0:
                    fog_status = "DELAYED"
                else:
                    fog_status = "OFFLINE"

            cutoff_60s = ref_now - 60.0
            recent_60s = [(ts, sz) for ts, sz in self._live_ingest_events if ts >= cutoff_60s]
            records_per_min = sum(sz for _, sz in recent_60s)
            batches_per_min = len(recent_60s)

            totals = {
                "total_records": self._total_records,
                "total_batches": len(self._seen_batches),
                "unique_collars": len(self._cow_stats),
                "alert_records": self._alert_records,
                "alert_rate_pct": round((self._alert_records / n) * 100.0, 1) if has_data else 0.0,
                "avg_edge_ms": round(self._sum_edge_ms / n, 2) if has_data else 0.0,
                "avg_fog_ms": round(self._sum_fog_ms / n, 2) if has_data else 0.0,
                "avg_cloud_ms": round(self._sum_cloud_batch_ms / nb, 2) if has_data else 0.0,
                "avg_e2e_ms": round(self._sum_e2e_ms / n, 1) if has_data else 0.0,
                "avg_payload_bytes": round(self._sum_payload_bytes / nb, 1) if has_data else 0.0,
            }

            fog_connection = {
                "fog_node": self._last_fog_node,
                "status": fog_status,
                "seconds_since_last_batch": age_sec,
                "records_per_min": records_per_min,
                "batches_per_min": batches_per_min,
                "total_wan_kb": round(self._sum_payload_bytes / 1024.0, 2),
                "avg_batch_size": avg_batch_size,
                "wan_reduction_pct": wan_reduction,
            }

            per_cow: list[dict[str, Any]] = []
            for cid in sorted(self._cow_stats):
                s = self._cow_stats[cid]
                cnt = max(1, s["readings"])
                alert_pct = (s["alerts"] / cnt) * 100.0
                if alert_pct >= 10.0 or s["max_temp"] > 40.0:
                    health = "HIGH_RISK"
                elif alert_pct >= 2.0 or s["alerts"] > 0:
                    health = "MONITOR"
                else:
                    health = "HEALTHY"
                per_cow.append(
                    {
                        "collar_id": cid,
                        "readings": s["readings"],
                        "alerts": s["alerts"],
                        "alert_pct": round(alert_pct, 1),
                        "avg_temp": round(s["sum_temp"] / cnt, 2),
                        "max_temp": round(s["max_temp"], 2),
                        "avg_activity_pct": round((s["sum_activity"] / cnt) * 100.0, 0),
                        "max_distance_km": round(s["max_distance_km"], 2),
                        "health_status": health,
                    }
                )

            return {
                "totals": totals,
                "fog_connection": fog_connection,
                "alert_breakdown": dict(self._alert_type_counts),
                "per_cow": per_cow,
                "recent_batches": list(self._recent_batches),
            }

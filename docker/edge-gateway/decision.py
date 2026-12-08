"""Edge Decision Engine for Solar Wearable Livestock Collars.

Unpacks 25-byte BLE-style frames (`!Bffffd`), updates per-animal sliding
histories, detects geofence breach / fever / immobility distress, performs
lightweight deterministic risk scoring, and measures exact `edge_proc_ms`.
"""

from __future__ import annotations

import math
import struct
import time
from collections import defaultdict, deque
from typing import Any

FRAME_STRUCT = struct.Struct("!Bffffd")
EARTH_RADIUS_KM = 6371.0

ALERT_GEOFENCE = "GEOFENCE_BREACH"
ALERT_FEVER = "FEVER_HEAT_STRESS"
ALERT_IMMOBILITY = "IMMOBILITY_DISTRESS"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in kilometers between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c


class EdgeDecisionEngine:
    """Stateful Edge anomaly detector and physiological risk scorer."""

    def __init__(
        self,
        farm_lat: float = 30.4000,
        farm_lon: float = -9.5000,
        safe_radius_km: float = 1.5,
        fever_temp_c: float = 39.5,
        immobility_avg_threshold: float = 0.05,
        immobility_min_samples: int = 3,
        history_window: int = 5,
        scoring_iterations: int = 400,
    ) -> None:
        self.farm_lat = farm_lat
        self.farm_lon = farm_lon
        self.safe_radius_km = safe_radius_km
        self.fever_temp_c = fever_temp_c
        self.immobility_avg_threshold = immobility_avg_threshold
        self.immobility_min_samples = immobility_min_samples
        self.history_window = max(immobility_min_samples, history_window)
        self.scoring_iterations = max(1, scoring_iterations)

        self._activity_history: dict[str, deque[float]] = defaultdict(
            lambda: deque(maxlen=self.history_window)
        )
        self._temp_history: dict[str, deque[float]] = defaultdict(
            lambda: deque(maxlen=self.history_window)
        )

    def _compute_risk_score(
        self,
        distance_km: float,
        temp: float,
        avg_activity: float,
        temp_hist: deque[float],
        act_hist: deque[float],
    ) -> float:
        """Run deterministic EWMA / variance risk scoring on recent samples."""
        geo_ratio = distance_km / max(0.1, self.safe_radius_km)
        temp_excess = max(0.0, temp - 38.5)
        inactivity_ratio = max(0.0, 1.0 - (avg_activity / 0.35))

        temp_mean = sum(temp_hist) / len(temp_hist)
        act_mean = sum(act_hist) / len(act_hist)
        temp_var = sum((t - temp_mean) ** 2 for t in temp_hist) / len(temp_hist)
        act_var = sum((a - act_mean) ** 2 for a in act_hist) / len(act_hist)

        # Lightweight deterministic feature fusion loop representing Edge DSP/scoring.
        acc = 0.0
        for idx in range(self.scoring_iterations):
            w = 1.0 / (idx + 1.0)
            signal = (
                0.40 * geo_ratio
                + 0.35 * temp_excess
                + 0.25 * inactivity_ratio
                + 0.05 * math.sqrt(temp_var + act_var)
            )
            acc += math.tanh(signal + w * 0.01)

        normalized = (acc / self.scoring_iterations) * 100.0
        return round(max(0.0, min(100.0, normalized)), 2)

    def process_frame(self, raw_bytes: bytes) -> dict[str, Any]:
        """Unpack a BLE frame, evaluate rules, and return enriched telemetry."""
        if len(raw_bytes) != FRAME_STRUCT.size:
            raise ValueError(
                f"Expected {FRAME_STRUCT.size}-byte frame, got {len(raw_bytes)} bytes"
            )

        t_start = time.perf_counter()
        collar_num, lat, lon, temp, activity, t_sent = FRAME_STRUCT.unpack(raw_bytes)
        collar_id = f"COW-{collar_num:02d}"

        act_hist = self._activity_history[collar_id]
        temp_hist = self._temp_history[collar_id]
        act_hist.append(float(activity))
        temp_hist.append(float(temp))

        distance_km = haversine_km(self.farm_lat, self.farm_lon, lat, lon)
        avg_activity = sum(act_hist) / len(act_hist)

        alerts: list[str] = []
        if distance_km > self.safe_radius_km:
            alerts.append(ALERT_GEOFENCE)
        if temp > self.fever_temp_c:
            alerts.append(ALERT_FEVER)
        if (
            len(act_hist) >= self.immobility_min_samples
            and avg_activity < self.immobility_avg_threshold
        ):
            alerts.append(ALERT_IMMOBILITY)

        risk_score = self._compute_risk_score(
            distance_km=distance_km,
            temp=temp,
            avg_activity=avg_activity,
            temp_hist=temp_hist,
            act_hist=act_hist,
        )

        if len(alerts) >= 2 or ALERT_FEVER in alerts or ALERT_IMMOBILITY in alerts:
            severity = "CRITICAL"
        elif alerts:
            severity = "WARNING"
        else:
            severity = "NORMAL"

        edge_proc_ms = (time.perf_counter() - t_start) * 1000.0

        return {
            "collar_id": collar_id,
            "collar_num": int(collar_num),
            "lat": round(float(lat), 6),
            "lon": round(float(lon), 6),
            "temp": round(float(temp), 2),
            "activity": round(float(activity), 4),
            "avg_activity": round(float(avg_activity), 4),
            "activity_samples": len(act_hist),
            "distance_km": round(float(distance_km), 4),
            "risk_score": risk_score,
            "alerts": alerts,
            "is_alert": bool(alerts),
            "severity": severity,
            "t_sent": float(t_sent),
            "t_edge": time.time(),
            "edge_proc_ms": round(edge_proc_ms, 4),
            "raw_frame_bytes": len(raw_bytes),
        }

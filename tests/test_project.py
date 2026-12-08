"""Unit and integration tests for livestock-edge-fog-yafs (Docker + YAFS)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest

import yaml

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT_DIR, "docker", "collar-sensor"))
sys.path.insert(0, os.path.join(ROOT_DIR, "docker", "edge-gateway"))
sys.path.insert(0, os.path.join(ROOT_DIR, "docker", "fog-farm-hub"))
sys.path.insert(0, os.path.join(ROOT_DIR, "docker", "cloud-analytics"))
sys.path.insert(0, os.path.join(ROOT_DIR, "scripts"))
sys.path.insert(0, os.path.join(ROOT_DIR, "yafs_sim"))

from analytics import CloudAnalyticsEngine
from config import load_config
from db import FogDatabase
from decision import (
    ALERT_FEVER,
    ALERT_GEOFENCE,
    ALERT_IMMOBILITY,
    EdgeDecisionEngine,
    haversine_km,
)
from plot_results import generate_charts, load_summary, write_markdown_report
from run_scenarios import run_all_scenarios
from sensor import FRAME_STRUCT, pack_frame
from summarize_docker_metrics import summarize_csv


class TestEdgeDecisionEngine(unittest.TestCase):
    def test_frame_size_and_haversine(self):
        frame = pack_frame(1, 30.4000, -9.5000, 38.6, 0.5, 1700000000.0)
        self.assertEqual(len(frame), 25)
        self.assertEqual(FRAME_STRUCT.size, 25)
        self.assertAlmostEqual(
            haversine_km(30.4000, -9.5000, 30.4000, -9.5000), 0.0, places=5
        )
        dist = haversine_km(30.4000, -9.5000, 30.4200, -9.5000)
        self.assertGreater(dist, 2.0)

    def test_normal_and_anomaly_detection(self):
        engine = EdgeDecisionEngine(scoring_iterations=50)
        t0 = time.time()

        rec = engine.process_frame(pack_frame(1, 30.401, -9.501, 38.7, 0.6, t0))
        self.assertEqual(rec["collar_id"], "COW-01")
        self.assertFalse(rec["is_alert"])
        self.assertEqual(rec["severity"], "NORMAL")
        self.assertGreater(rec["edge_proc_ms"], 0.0)

        rec_gf = engine.process_frame(pack_frame(1, 30.425, -9.500, 40.2, 0.4, t0 + 1))
        self.assertIn(ALERT_GEOFENCE, rec_gf["alerts"])
        self.assertIn(ALERT_FEVER, rec_gf["alerts"])
        self.assertEqual(rec_gf["severity"], "CRITICAL")

    def test_immobility_requires_at_least_three_samples(self):
        engine = EdgeDecisionEngine(scoring_iterations=20)
        t0 = time.time()

        r1 = engine.process_frame(pack_frame(2, 30.400, -9.500, 38.6, 0.01, t0))
        r2 = engine.process_frame(pack_frame(2, 30.400, -9.500, 38.6, 0.01, t0 + 1))
        self.assertNotIn(ALERT_IMMOBILITY, r1["alerts"])
        self.assertNotIn(ALERT_IMMOBILITY, r2["alerts"])

        r3 = engine.process_frame(pack_frame(2, 30.400, -9.500, 38.6, 0.01, t0 + 2))
        self.assertIn(ALERT_IMMOBILITY, r3["alerts"])
        self.assertEqual(r3["severity"], "CRITICAL")


class TestFogDatabase(unittest.TestCase):
    def test_realtime_alerts_ack_and_post_sync_pruning(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = FogDatabase(os.path.join(tmp, "fog_farm.db"))
            now = 10000.0

            id1 = db.insert_telemetry(
                {
                    "collar_id": "COW-01",
                    "lat": 30.4,
                    "lon": -9.5,
                    "temp": 38.6,
                    "activity": 0.5,
                    "avg_activity": 0.5,
                    "distance_km": 0.1,
                    "risk_score": 5.0,
                    "alerts": [],
                    "is_alert": False,
                    "severity": "NORMAL",
                    "t_sent": now - 500,
                    "edge_proc_ms": 2.1,
                },
                fog_proc_ms=3.2,
                received_at=now - 500,
            )
            id2 = db.insert_telemetry(
                {
                    "collar_id": "COW-02",
                    "lat": 30.4,
                    "lon": -9.5,
                    "temp": 38.7,
                    "activity": 0.6,
                    "avg_activity": 0.6,
                    "distance_km": 0.1,
                    "risk_score": 5.0,
                    "alerts": [],
                    "is_alert": False,
                    "severity": "NORMAL",
                    "t_sent": now - 10,
                    "edge_proc_ms": 2.0,
                },
                fog_proc_ms=3.0,
                received_at=now - 10,
            )
            db.mark_telemetry_synced([id1])
            self.assertEqual(len(db.fetch_unsynced_telemetry()), 1)
            self.assertEqual(db.fetch_unsynced_telemetry()[0]["id"], id2)

            pruned = db.prune_old_telemetry(retention_sec=100.0, max_rows=100, now=now)
            self.assertEqual(pruned, 1)

            a1 = db.insert_alert(
                {
                    "collar_id": "COW-01",
                    "alerts": [ALERT_FEVER],
                    "severity": "CRITICAL",
                    "temp": 40.3,
                    "distance_km": 0.2,
                    "avg_activity": 0.2,
                    "risk_score": 70.0,
                    "edge_proc_ms": 2.2,
                },
                fog_proc_ms=1.1,
                created_at=now - 2,
            )
            a2 = db.insert_alert(
                {
                    "collar_id": "COW-03",
                    "alerts": [ALERT_GEOFENCE],
                    "severity": "WARNING",
                    "temp": 38.8,
                    "distance_km": 1.9,
                    "avg_activity": 0.7,
                    "risk_score": 45.0,
                    "edge_proc_ms": 2.0,
                },
                fog_proc_ms=1.0,
                created_at=now - 1,
            )

            a1_dup = db.insert_alert(
                {
                    "collar_id": "COW-01",
                    "alerts": [ALERT_FEVER],
                    "severity": "CRITICAL",
                    "temp": 40.6,
                    "distance_km": 0.2,
                    "avg_activity": 0.2,
                    "risk_score": 75.0,
                    "edge_proc_ms": 2.0,
                },
                fog_proc_ms=1.0,
                created_at=now - 0.5,
            )
            self.assertEqual(a1_dup, a1)

            stats = db.get_stats()
            self.assertEqual(stats["active_alerts"], 2)
            self.assertEqual(stats["active_critical"], 1)

            acked = db.acknowledge_alerts(alert_id=a2, by="tester")
            self.assertEqual(acked, 1)
            active = db.get_alerts(status="active")
            self.assertEqual([a["id"] for a in active], [a1])
            self.assertEqual(active[0]["occurrences"], 2)

            acked_rest = db.acknowledge_alerts(ack_all=True, by="tester")
            self.assertEqual(acked_rest, 1)
            self.assertEqual(db.get_alerts(status="active"), [])

            a1_new = db.insert_alert(
                {
                    "collar_id": "COW-01",
                    "alerts": [ALERT_FEVER],
                    "severity": "CRITICAL",
                    "temp": 40.1,
                    "distance_km": 0.2,
                    "avg_activity": 0.2,
                    "risk_score": 68.0,
                    "edge_proc_ms": 2.0,
                },
                fog_proc_ms=1.0,
                created_at=now + 1.0,
            )
            self.assertNotEqual(a1_new, a1)
            self.assertEqual(db.get_alerts(status="active")[0]["occurrences"], 1)


class TestCloudAndBridgeAndYafs(unittest.TestCase):
    def test_cloud_analytics_and_summarize_bridge(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = os.path.join(tmp, "metrics.csv")
            yafs_json = os.path.join(tmp, "calibrated_params.json")
            engine = CloudAnalyticsEngine(results_csv=csv_path, work_iterations=100)

            now = time.time()
            batch = {
                "batch_id": "b001",
                "records": [
                    {
                        "collar_id": "COW-01",
                        "lat": 30.4,
                        "lon": -9.5,
                        "temp": 38.8,
                        "activity": 0.5,
                        "distance_km": 0.2,
                        "risk_score": 10.0,
                        "alerts": [],
                        "is_alert": False,
                        "t_sent": now - 0.1,
                        "edge_proc_ms": 5.5,
                        "fog_proc_ms": 7.5,
                        "raw_frame_bytes": 25,
                    },
                    {
                        "collar_id": "COW-02",
                        "lat": 30.42,
                        "lon": -9.5,
                        "temp": 40.1,
                        "activity": 0.2,
                        "distance_km": 2.2,
                        "risk_score": 82.0,
                        "alerts": [ALERT_GEOFENCE, ALERT_FEVER],
                        "is_alert": True,
                        "t_sent": now - 0.12,
                        "edge_proc_ms": 6.2,
                        "fog_proc_ms": 8.1,
                        "raw_frame_bytes": 25,
                    },
                ],
            }
            payload_bytes = len(json.dumps(batch).encode("utf-8"))
            res = engine.process_batch(batch, payload_bytes=payload_bytes)
            self.assertEqual(res["processed"], 2)
            self.assertGreater(res["cloud_proc_ms"], 0.0)

            dash = engine.get_dashboard_summary()
            self.assertEqual(dash["totals"]["total_records"], 2)
            self.assertEqual(dash["totals"]["total_batches"], 1)
            self.assertEqual(len(dash["per_cow"]), 2)
            self.assertEqual(dash["recent_batches"][0]["batch_id"], "b001")
            self.assertEqual(dash["fog_connection"]["status"], "ONLINE")
            self.assertEqual(dash["fog_connection"]["records_per_min"], 2)
            self.assertEqual(dash["alert_breakdown"]["GEOFENCE_BREACH"], 1)
            self.assertEqual(dash["alert_breakdown"]["FEVER_HEAT_STRESS"], 1)

            dash_late = engine.get_dashboard_summary(now=time.time() + 60.0)
            self.assertEqual(dash_late["fog_connection"]["status"], "OFFLINE")

            summary = summarize_csv(csv_path)
            self.assertEqual(summary["total_records"], 2)
            self.assertEqual(summary["alert_records"], 1)
            with open(yafs_json, "w", encoding="utf-8") as fh:
                json.dump(summary["yafs_calibration"], fh)

            cfg = load_config(params_json=yafs_json, sim_duration_sec=20.0)
            self.assertAlmostEqual(
                cfg.edge_proc_ms, summary["edge_proc_ms"]["mean"], places=3
            )

    def test_yafs_scenarios_and_plotter(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config(sim_duration_sec=30.0)
            summaries = run_all_scenarios(cfg, output_dir=tmp, engine_choice="fallback")
            by_id = {s["scenario_id"]: s for s in summaries}

            self.assertLess(
                by_id["C_Edge_Fog_Cloud"]["urgent_alert_mean_ms"],
                by_id["B_Fog_Based"]["urgent_alert_mean_ms"],
            )
            self.assertLess(
                by_id["B_Fog_Based"]["urgent_alert_mean_ms"],
                by_id["A_Cloud_Only"]["urgent_alert_mean_ms"],
            )
            self.assertLess(
                by_id["C_Edge_Fog_Cloud"]["messages_reaching_cloud"],
                by_id["A_Cloud_Only"]["messages_reaching_cloud"],
            )
            self.assertLess(
                by_id["B_Fog_Based"]["messages_reaching_cloud"],
                by_id["A_Cloud_Only"]["messages_reaching_cloud"],
            )
            self.assertGreaterEqual(by_id["D_Stress_10x"]["edge_utilization_pct"], 95.0)
            self.assertGreater(
                by_id["D_Stress_10x"]["urgent_alert_mean_ms"],
                by_id["C_Edge_Fog_Cloud"]["urgent_alert_mean_ms"] * 10.0,
            )

            rows = load_summary(os.path.join(tmp, "scenario_summary.csv"))
            charts = generate_charts(rows, tmp)
            report = write_markdown_report(rows, charts, tmp)
            self.assertTrue(os.path.exists(report))
            self.assertEqual(len(charts), 4)
            for ch in charts:
                self.assertTrue(os.path.exists(ch))


class TestComposeConfig(unittest.TestCase):
    def test_baseline_healthchecks_isolation_and_netem_overlay(self):
        with open(os.path.join(ROOT_DIR, "docker-compose.yml"), "r", encoding="utf-8") as fh:
            base = yaml.safe_load(fh)
        with open(
            os.path.join(ROOT_DIR, "docker-compose.netem.yml"), "r", encoding="utf-8"
        ) as fh:
            overlay = yaml.safe_load(fh)

        for name, svc in base["services"].items():
            self.assertNotIn("cap_add", svc, f"Baseline service {name} must not have cap_add")

        self.assertIn("healthcheck", base["services"]["cloud-analytics"])
        self.assertIn("healthcheck", base["services"]["fog-farm-hub"])
        self.assertEqual(
            base["services"]["fog-farm-hub"]["depends_on"]["cloud-analytics"]["condition"],
            "service_healthy",
        )
        self.assertEqual(
            base["services"]["edge-gateway"]["depends_on"]["fog-farm-hub"]["condition"],
            "service_healthy",
        )

        self.assertEqual(
            set(overlay["services"].keys()),
            {"edge-gateway", "fog-farm-hub", "cloud-analytics"},
        )
        for name, svc in overlay["services"].items():
            self.assertEqual(svc.get("cap_add"), ["NET_ADMIN"], f"{name} missing NET_ADMIN")


if __name__ == "__main__":
    unittest.main()

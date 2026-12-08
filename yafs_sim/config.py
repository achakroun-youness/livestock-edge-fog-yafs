"""Calibrated YAFS Simulation Configuration.

Bridges real Docker measurements (`results/metrics.csv` or
`calibrated_params.json`) into YAFS node capacities (IPT), module instruction
counts, payload sizes (bytes), network latencies, and workload sizing.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_THIS_DIR)
_SCRIPTS_DIR = os.path.join(_ROOT_DIR, "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)


@dataclass
class CalibratedConfig:
    """All simulation inputs grounded in Docker container measurements."""

    edge_proc_ms: float = 6.0
    fog_proc_ms: float = 8.0
    cloud_proc_ms: float = 18.0
    cloud_proc_per_record_ms: float = 1.8

    raw_frame_bytes: int = 25
    telemetry_payload_bytes: int = 280
    alert_payload_bytes: int = 320
    cloud_batch_payload_bytes: int = 2800
    batch_size: int = 10
    alert_probability: float = 0.15

    # Proportional to Docker cgroup CPU limits: Edge=0.25, Fog=0.50, Cloud=1.00
    edge_ipt: float = 2500.0
    fog_ipt: float = 5000.0
    cloud_ipt: float = 10000.0

    # Link propagation delays (ms) and bandwidths (bytes/ms == kB/s -> Mbps*125)
    ble_pr_ms: float = 2.0
    ble_bw_bytes_per_ms: float = 125.0
    lan_pr_ms: float = 8.0
    lan_bw_bytes_per_ms: float = 2500.0
    wan_pr_ms: float = 65.0
    wan_bw_bytes_per_ms: float = 625.0

    num_edge_gateways: int = 2
    send_interval_sec: float = 1.0
    sim_duration_sec: float = 60.0
    target_normal_edge_util: float = 0.18
    stress_multiplier: int = 10
    calibration_source: str = "baseline_defaults"

    @property
    def normal_collars_per_edge(self) -> int:
        edge_sec = max(0.0005, self.edge_proc_ms / 1000.0)
        count = int(round((self.target_normal_edge_util * self.send_interval_sec) / edge_sec))
        return max(15, min(300, count))

    @property
    def stress_collars_per_edge(self) -> int:
        return self.normal_collars_per_edge * self.stress_multiplier

    @property
    def decision_instructions(self) -> float:
        return round((self.edge_proc_ms / 1000.0) * self.edge_ipt, 4)

    @property
    def aggregator_instructions(self) -> float:
        return round((self.fog_proc_ms / 1000.0) * self.fog_ipt, 4)

    @property
    def cloud_instructions(self) -> float:
        return round((self.cloud_proc_ms / 1000.0) * self.cloud_ipt, 4)


def load_config(
    params_json: str | None = None,
    metrics_csv: str | None = None,
    sim_duration_sec: float = 60.0,
) -> CalibratedConfig:
    """Load configuration from calibrated JSON, Docker metrics.csv, or defaults."""
    cfg = CalibratedConfig(sim_duration_sec=sim_duration_sec)
    data: dict | None = None

    if metrics_csv and os.path.exists(metrics_csv):
        from summarize_docker_metrics import summarize_csv

        summary = summarize_csv(metrics_csv)
        data = summary["yafs_calibration"]
        cfg.calibration_source = f"metrics_csv:{os.path.abspath(metrics_csv)}"
    elif params_json and os.path.exists(params_json):
        with open(params_json, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        cfg.calibration_source = f"params_json:{os.path.abspath(params_json)}"

    if data:
        cfg.edge_proc_ms = max(0.5, float(data.get("edge_proc_ms", cfg.edge_proc_ms)))
        cfg.fog_proc_ms = max(0.5, float(data.get("fog_proc_ms", cfg.fog_proc_ms)))
        cfg.cloud_proc_ms = max(1.0, float(data.get("cloud_proc_ms", cfg.cloud_proc_ms)))
        cfg.cloud_proc_per_record_ms = max(
            0.5, float(data.get("cloud_proc_per_record_ms", cfg.cloud_proc_per_record_ms))
        )
        cfg.raw_frame_bytes = int(data.get("raw_frame_bytes", cfg.raw_frame_bytes))
        cfg.telemetry_payload_bytes = int(
            data.get("telemetry_payload_bytes", cfg.telemetry_payload_bytes)
        )
        cfg.cloud_batch_payload_bytes = int(
            data.get("cloud_batch_payload_bytes", cfg.cloud_batch_payload_bytes)
        )
        cfg.batch_size = max(1, int(data.get("batch_size", cfg.batch_size)))
        cfg.alert_probability = float(
            data.get("alert_probability", cfg.alert_probability)
        )

    return cfg

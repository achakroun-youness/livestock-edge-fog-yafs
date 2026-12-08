"""Edge-Fog-Cloud Topology Definition for YAFS and Fallback Simulator."""

from __future__ import annotations

from typing import Any

from config import CalibratedConfig


def build_topology_dict(cfg: CalibratedConfig) -> dict[str, Any]:
    """Return a YAFS-compatible topology JSON/dict structure."""
    entities = [
        {"id": 0, "model": "Cloud_0", "tier": "cloud", "IPT": cfg.cloud_ipt, "RAM": 512, "COST": 3},
        {"id": 1, "model": "Fog_0", "tier": "fog", "IPT": cfg.fog_ipt, "RAM": 256, "COST": 2},
        {"id": 2, "model": "Edge_0", "tier": "edge", "IPT": cfg.edge_ipt, "RAM": 128, "COST": 1},
        {"id": 3, "model": "Edge_1", "tier": "edge", "IPT": cfg.edge_ipt, "RAM": 128, "COST": 1},
        {"id": 4, "model": "SensorCluster_0", "tier": "sensor", "IPT": 500.0, "RAM": 64, "COST": 0},
        {"id": 5, "model": "SensorCluster_1", "tier": "sensor", "IPT": 500.0, "RAM": 64, "COST": 0},
    ]

    links = [
        {"s": 4, "d": 2, "BW": cfg.ble_bw_bytes_per_ms, "PR": cfg.ble_pr_ms, "label": "BLE_0"},
        {"s": 5, "d": 3, "BW": cfg.ble_bw_bytes_per_ms, "PR": cfg.ble_pr_ms, "label": "BLE_1"},
        {"s": 2, "d": 1, "BW": cfg.lan_bw_bytes_per_ms, "PR": cfg.lan_pr_ms, "label": "LAN_0"},
        {"s": 3, "d": 1, "BW": cfg.lan_bw_bytes_per_ms, "PR": cfg.lan_pr_ms, "label": "LAN_1"},
        {"s": 1, "d": 0, "BW": cfg.wan_bw_bytes_per_ms, "PR": cfg.wan_pr_ms, "label": "WAN"},
    ]

    return {"entity": entities, "link": links}


def build_yafs_topology(cfg: CalibratedConfig):
    """Instantiate a native `yafs.topology.Topology` object."""
    from yafs.topology import Topology

    t = Topology()
    t.load(build_topology_dict(cfg))
    return t

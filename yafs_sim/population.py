"""Workload Population Definitions for YAFS and Fallback Simulator."""

from __future__ import annotations

from dataclasses import dataclass

from config import CalibratedConfig
from placement_policies import ScenarioSpec


@dataclass(frozen=True)
class SensorSourceSpec:
    """Describes a collar cluster generating periodic M.RAW frames."""

    cluster_node_id: int
    cluster_model: str
    edge_node_id: int
    edge_model: str
    num_collars: int
    send_interval_ms: float


def get_population_specs(
    cfg: CalibratedConfig, scenario: ScenarioSpec
) -> list[SensorSourceSpec]:
    """Return sensor cluster emission schedules for Edge_0 and Edge_1."""
    interval_ms = cfg.send_interval_sec * 1000.0
    return [
        SensorSourceSpec(
            cluster_node_id=4,
            cluster_model="SensorCluster_0",
            edge_node_id=2,
            edge_model="Edge_0",
            num_collars=scenario.collars_per_edge,
            send_interval_ms=interval_ms,
        ),
        SensorSourceSpec(
            cluster_node_id=5,
            cluster_model="SensorCluster_1",
            edge_node_id=3,
            edge_model="Edge_1",
            num_collars=scenario.collars_per_edge,
            send_interval_ms=interval_ms,
        ),
    ]


def build_yafs_population(cfg: CalibratedConfig, scenario: ScenarioSpec):
    """Build a native `yafs.population.Statical` population generator."""
    from yafs.distribution import deterministicDistribution
    from yafs.population import Statical

    pop = Statical(name=f"Pop_{scenario.scenario_id}")
    sources = get_population_specs(cfg, scenario)
    for src in sources:
        inter_arrival_ms = src.send_interval_ms / max(1, src.num_collars)
        dist = deterministicDistribution(name=f"Det_{src.cluster_model}", time=inter_arrival_ms)
        pop.set_src_control(
            {
                "model": src.cluster_model,
                "number": 1,
                "message": "M.RAW",
                "distribution": dist,
            }
        )
    return pop

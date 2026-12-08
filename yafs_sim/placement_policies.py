"""Scenario Definitions and Module Placement Policies (A, B, C, D)."""

from __future__ import annotations

from dataclasses import dataclass

from config import CalibratedConfig


@dataclass(frozen=True)
class ScenarioSpec:
    """Complete definition of one simulation scenario."""

    scenario_id: str
    title: str
    description: str
    decision_tier: str
    aggregator_tier: str
    cloud_tier: str
    fog_batching: bool
    collars_per_edge: int

    @property
    def total_collars(self) -> int:
        return self.collars_per_edge * 2


def get_scenarios(cfg: CalibratedConfig) -> list[ScenarioSpec]:
    """Return the ordered list of Scenarios A, B, C, and D."""
    normal = cfg.normal_collars_per_edge
    stress = cfg.stress_collars_per_edge

    return [
        ScenarioSpec(
            scenario_id="A_Cloud_Only",
            title="Scenario A: Cloud-Only",
            description="Decision, aggregation, and analytics all placed on Cloud_0 (no Fog filtering).",
            decision_tier="cloud",
            aggregator_tier="cloud",
            cloud_tier="cloud",
            fog_batching=False,
            collars_per_edge=normal,
        ),
        ScenarioSpec(
            scenario_id="B_Fog_Based",
            title="Scenario B: Fog-Based",
            description="Decision and aggregation placed on Fog_0; batched analytics on Cloud_0.",
            decision_tier="fog",
            aggregator_tier="fog",
            cloud_tier="cloud",
            fog_batching=True,
            collars_per_edge=normal,
        ),
        ScenarioSpec(
            scenario_id="C_Edge_Fog_Cloud",
            title="Scenario C: Edge-Fog-Cloud",
            description="Decision on Edge_0/Edge_1, aggregation on Fog_0, analytics on Cloud_0.",
            decision_tier="edge",
            aggregator_tier="fog",
            cloud_tier="cloud",
            fog_batching=True,
            collars_per_edge=normal,
        ),
        ScenarioSpec(
            scenario_id="D_Stress_10x",
            title="Scenario D: Edge-Fog-Cloud (10x Stress)",
            description="Same placement as Scenario C with 10x collar density to saturate Edge gateways.",
            decision_tier="edge",
            aggregator_tier="fog",
            cloud_tier="cloud",
            fog_batching=True,
            collars_per_edge=stress,
        ),
    ]


def build_yafs_placement(scenario: ScenarioSpec):
    """Build a native `yafs.placement.Placement` subclass for the given scenario."""
    from yafs.placement import Placement

    class ScenarioPlacement(Placement):
        def initial_allocation(self, sim, app_name):
            app = sim.apps[app_name]
            services = app.services

            cloud_id = sim.topology.find_IDs({"model": "Cloud_0"})[0]
            fog_id = sim.topology.find_IDs({"model": "Fog_0"})[0]
            edge_ids = [
                sim.topology.find_IDs({"model": "Edge_0"})[0],
                sim.topology.find_IDs({"model": "Edge_1"})[0],
            ]

            if scenario.decision_tier == "cloud":
                sim.deploy_module(app_name, "Decision", services["Decision"], [cloud_id])
            elif scenario.decision_tier == "fog":
                sim.deploy_module(app_name, "Decision", services["Decision"], [fog_id])
            else:
                sim.deploy_module(app_name, "Decision", services["Decision"], edge_ids)

            agg_target = cloud_id if scenario.aggregator_tier == "cloud" else fog_id
            sim.deploy_module(app_name, "Aggregator", services["Aggregator"], [agg_target])
            sim.deploy_module(app_name, "CloudAnalytics", services["CloudAnalytics"], [cloud_id])

    return ScenarioPlacement(name=f"Placement_{scenario.scenario_id}")

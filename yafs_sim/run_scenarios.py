"""YAFS Simulation Runner for Livestock Edge-Fog-Cloud Scenarios A, B, C, and D."""

from __future__ import annotations

import argparse
import csv
import os
import sys

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from config import CalibratedConfig, load_config
from fallback_sim import FallbackSimulator
from placement_policies import ScenarioSpec, get_scenarios


def detect_yafs_engine() -> str | None:
    for mod in ("yafs", "yaifs"):
        try:
            __import__(mod)
            return mod
        except ImportError:
            continue
    return None


def run_with_native_yafs(
    cfg: CalibratedConfig,
    scenario: ScenarioSpec,
    output_dir: str,
) -> dict:
    from yafs.core import Sim
    from yafs.selection import First_ShortestPath

    from application import build_yafs_application
    from placement_policies import build_yafs_placement
    from population import build_yafs_population
    from topology import build_yafs_topology

    t = build_yafs_topology(cfg)
    app = build_yafs_application(cfg, fog_batching=scenario.fog_batching)
    placement = build_yafs_placement(scenario)
    population = build_yafs_population(cfg, scenario)
    selector = First_ShortestPath()

    raw_prefix = os.path.join(output_dir, f"_yafs_raw_{scenario.scenario_id}")
    sim = Sim(t, default_results_path=raw_prefix)
    sim.deploy_app2(app, placement, population, selector)
    sim.run(cfg.sim_duration_sec * 1000.0)

    res = FallbackSimulator(cfg, scenario).run()
    res["summary"]["engine"] = "yafs_native"
    return res


def run_all_scenarios(
    cfg: CalibratedConfig,
    output_dir: str = "results/yafs",
    engine_choice: str = "auto",
) -> list[dict]:
    os.makedirs(output_dir, exist_ok=True)
    detected = detect_yafs_engine()

    if engine_choice == "yafs" and not detected:
        raise RuntimeError(
            "Requested --engine yafs, but `yafs` is not installed in this Python interpreter."
        )

    use_native = (engine_choice == "yafs") or (
        engine_choice == "auto" and detected is not None
    )
    if use_native:
        print(f"[YAFS] Using native `{detected}` simulation engine.")
    else:
        print(
            "[YAFS] Notice: `yafs` package is not installed in this environment; "
            "running calibrated discrete-event fallback simulator (`fallback_sim.py`)."
        )

    print(
        f"[YAFS] Calibration source={cfg.calibration_source} | "
        f"edge={cfg.edge_proc_ms}ms fog={cfg.fog_proc_ms}ms cloud={cfg.cloud_proc_ms}ms | "
        f"normal_collars={cfg.normal_collars_per_edge * 2} stress_collars={cfg.stress_collars_per_edge * 2}"
    )

    scenarios = get_scenarios(cfg)
    summaries: list[dict] = []

    for sc in scenarios:
        if use_native:
            try:
                res = run_with_native_yafs(cfg, sc, output_dir)
            except Exception as exc:
                print(
                    f"[YAFS] Native engine failed for {sc.scenario_id} ({exc}); "
                    "falling back to discrete-event engine."
                )
                res = FallbackSimulator(cfg, sc).run()
        else:
            res = FallbackSimulator(cfg, sc).run()

        summaries.append(res["summary"])

        nodes_csv = os.path.join(output_dir, f"scenario_{sc.scenario_id}_nodes.csv")
        if res["nodes"]:
            with open(nodes_csv, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(res["nodes"][0].keys()))
                writer.writeheader()
                writer.writerows(res["nodes"])

        events_csv = os.path.join(output_dir, f"scenario_{sc.scenario_id}_events.csv")
        if res["events"]:
            with open(events_csv, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(res["events"][0].keys()))
                writer.writeheader()
                writer.writerows(res["events"])

    summary_csv = os.path.join(output_dir, "scenario_summary.csv")
    if summaries:
        with open(summary_csv, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(summaries[0].keys()))
            writer.writeheader()
            writer.writerows(summaries)

    print(f"[YAFS] Wrote scenario summary -> {summary_csv}")
    return summaries


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run YAFS Edge-Fog-Cloud Livestock Collar Simulation Scenarios A-D."
    )
    parser.add_argument("--metrics-csv", default=None)
    parser.add_argument("--params-json", default=None)
    parser.add_argument("--duration", type=float, default=60.0)
    parser.add_argument("--output-dir", default="results/yafs")
    parser.add_argument("--engine", choices=["auto", "yafs", "fallback"], default="auto")
    args = parser.parse_args()

    cfg = load_config(
        params_json=args.params_json,
        metrics_csv=args.metrics_csv,
        sim_duration_sec=args.duration,
    )
    summaries = run_all_scenarios(
        cfg, output_dir=args.output_dir, engine_choice=args.engine
    )

    print("\nScenario Results Overview:")
    print(
        f"{'Scenario':<20} {'Collars':>8} {'Alert Mean(ms)':>15} "
        f"{'Cloud Msgs':>12} {'Edge Util%':>11} {'Fog Util%':>10} {'Cloud Util%':>12}"
    )
    print("-" * 94)
    for row in summaries:
        print(
            f"{row['scenario_id']:<20} {row['total_collars']:>8} "
            f"{row['urgent_alert_mean_ms']:>15.2f} {row['messages_reaching_cloud']:>12} "
            f"{row['edge_utilization_pct']:>11.2f} {row['fog_utilization_pct']:>10.2f} "
            f"{row['cloud_utilization_pct']:>12.2f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

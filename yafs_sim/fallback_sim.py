"""Discrete-Event Fallback Simulator (SimPy/YAFS-equivalent).

Used automatically when upstream `yafs` / `simpy` packages are not installed in
the active Python interpreter (e.g., Python 3.14+). Uses the exact same
calibrated topology, DAG instructions, payload sizes, and placement policies.
"""

from __future__ import annotations

import heapq
import math
import random
from collections import defaultdict
from typing import Any

from config import CalibratedConfig
from placement_policies import ScenarioSpec
from population import get_population_specs
from topology import build_topology_dict


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (p / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return ordered[lo]
    frac = rank - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


class FallbackSimulator:
    """Heap-based discrete-event Edge-Fog-Cloud simulator."""

    def __init__(
        self,
        cfg: CalibratedConfig,
        scenario: ScenarioSpec,
        seed: int = 42,
    ) -> None:
        self.cfg = cfg
        self.scenario = scenario
        self.rng = random.Random(seed)
        self.topo = build_topology_dict(cfg)
        self.nodes: dict[int, dict[str, Any]] = {
            e["id"]: e for e in self.topo["entity"]
        }
        self.links: dict[tuple[int, int], dict[str, Any]] = {}
        for link in self.topo["link"]:
            self.links[(link["s"], link["d"])] = link
            self.links[(link["d"], link["s"])] = link

        self.node_free_at_ms: dict[int, float] = {nid: 0.0 for nid in self.nodes}
        self.node_busy_ms: dict[int, float] = {nid: 0.0 for nid in self.nodes}
        self.node_served_ops: dict[int, int] = {nid: 0 for nid in self.nodes}
        self.node_queued_events: dict[int, int] = {nid: 0 for nid in self.nodes}
        self.node_max_wait_ms: dict[int, float] = {nid: 0.0 for nid in self.nodes}
        self._path_cache: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def _resolve_path(self, src_id: int, dst_id: int) -> list[tuple[int, int]]:
        """BFS shortest path in our tree/mesh topology (cached)."""
        if src_id == dst_id:
            return []
        cached = self._path_cache.get((src_id, dst_id))
        if cached is not None:
            return cached
        adj: dict[int, list[int]] = defaultdict(list)
        for u, v in self.links:
            adj[u].append(v)

        queue = [(src_id, [src_id])]
        visited = {src_id}
        while queue:
            curr, path = queue.pop(0)
            if curr == dst_id:
                edges = [(path[i], path[i + 1]) for i in range(len(path) - 1)]
                self._path_cache[(src_id, dst_id)] = edges
                return edges
            for nxt in adj[curr]:
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append((nxt, [*path, nxt]))
        raise RuntimeError(f"No path between node {src_id} and {dst_id}")

    def _network_delay_ms(self, src_id: int, dst_id: int, msg_bytes: int) -> float:
        total = 0.0
        for u, v in self._resolve_path(src_id, dst_id):
            link = self.links[(u, v)]
            total += float(link["PR"]) + (msg_bytes / float(link["BW"]))
        return total

    def _schedule_cpu(
        self, node_id: int, arrival_ms: float, instructions: float
    ) -> tuple[float, float, float]:
        ipt = float(self.nodes[node_id]["IPT"])
        service_ms = (instructions / ipt) * 1000.0
        free_at = self.node_free_at_ms[node_id]
        start_ms = max(arrival_ms, free_at)
        wait_ms = max(0.0, start_ms - arrival_ms)
        finish_ms = start_ms + service_ms
        self.node_free_at_ms[node_id] = finish_ms
        self.node_busy_ms[node_id] += service_ms
        self.node_served_ops[node_id] += 1
        if wait_ms > 0.001:
            self.node_queued_events[node_id] += 1
        if wait_ms > self.node_max_wait_ms[node_id]:
            self.node_max_wait_ms[node_id] = wait_ms
        return finish_ms, wait_ms, service_ms

    def _target_node(self, tier: str, edge_node_id: int) -> int:
        if tier == "cloud":
            return 0
        if tier == "fog":
            return 1
        return edge_node_id

    def run(self) -> dict[str, Any]:
        """Execute discrete-event simulation for cfg.sim_duration_sec."""
        horizon_ms = self.cfg.sim_duration_sec * 1000.0
        sources = get_population_specs(self.cfg, self.scenario)

        pq: list[tuple[float, int, Any, bool]] = []
        seq = 0
        for src in sources:
            step_ms = src.send_interval_ms / max(1, src.num_collars)
            t = 0.0
            while t < horizon_ms:
                is_alert = self.rng.random() < self.cfg.alert_probability
                heapq.heappush(pq, (t, seq, src, is_alert))
                seq += 1
                t += step_ms

        urgent_latencies_ms: list[float] = []
        urgent_net_ms: list[float] = []
        urgent_queue_ms: list[float] = []
        urgent_proc_ms: list[float] = []
        cloud_e2e_latencies_ms: list[float] = []
        events_sample: list[dict[str, Any]] = []

        total_generated = 0
        total_alerts = 0
        messages_to_cloud = 0
        agg_counter_by_node: dict[int, int] = defaultdict(int)

        while pq:
            t_gen_ms, event_id, src, is_alert = heapq.heappop(pq)
            total_generated += 1

            decision_node = self._target_node(
                self.scenario.decision_tier, src.edge_node_id
            )
            agg_node = self._target_node(
                self.scenario.aggregator_tier, src.edge_node_id
            )
            cloud_node = 0

            net1_ms = self._network_delay_ms(
                src.cluster_node_id, decision_node, self.cfg.raw_frame_bytes
            )
            arr1_ms = t_gen_ms + net1_ms
            fin1_ms, wait1_ms, proc1_ms = self._schedule_cpu(
                decision_node, arr1_ms, self.cfg.decision_instructions
            )

            if is_alert:
                total_alerts += 1
                alert_total_ms = fin1_ms - t_gen_ms
                urgent_latencies_ms.append(alert_total_ms)
                urgent_net_ms.append(net1_ms)
                urgent_queue_ms.append(wait1_ms)
                urgent_proc_ms.append(proc1_ms)

            net2_ms = self._network_delay_ms(
                decision_node, agg_node, self.cfg.telemetry_payload_bytes
            )
            arr2_ms = fin1_ms + net2_ms
            fin2_ms, _wait2_ms, _proc2_ms = self._schedule_cpu(
                agg_node, arr2_ms, self.cfg.aggregator_instructions
            )

            reached_cloud = False
            cloud_total_ms = None
            if not self.scenario.fog_batching:
                reached_cloud = True
                messages_to_cloud += 1
                net3_ms = self._network_delay_ms(
                    agg_node, cloud_node, self.cfg.telemetry_payload_bytes
                )
                per_rec_inst = max(
                    10.0,
                    (self.cfg.cloud_proc_per_record_ms / 1000.0) * self.cfg.cloud_ipt
                    + 10.0,
                )
                fin3_ms, _w3, _p3 = self._schedule_cpu(
                    cloud_node, fin2_ms + net3_ms, per_rec_inst
                )
                cloud_total_ms = fin3_ms - t_gen_ms
                cloud_e2e_latencies_ms.append(cloud_total_ms)
            else:
                agg_counter_by_node[agg_node] += 1
                if agg_counter_by_node[agg_node] % self.cfg.batch_size == 0:
                    reached_cloud = True
                    messages_to_cloud += 1
                    net3_ms = self._network_delay_ms(
                        agg_node, cloud_node, self.cfg.cloud_batch_payload_bytes
                    )
                    fin3_ms, _w3, _p3 = self._schedule_cpu(
                        cloud_node, fin2_ms + net3_ms, self.cfg.cloud_instructions
                    )
                    cloud_total_ms = fin3_ms - t_gen_ms
                    cloud_e2e_latencies_ms.append(cloud_total_ms)

            if len(events_sample) < 500 or is_alert:
                if len(events_sample) < 2000:
                    events_sample.append(
                        {
                            "event_id": event_id,
                            "source": src.cluster_model,
                            "t_gen_ms": round(t_gen_ms, 3),
                            "decision_node": self.nodes[decision_node]["model"],
                            "is_alert": int(is_alert),
                            "net_to_decision_ms": round(net1_ms, 3),
                            "queue_decision_ms": round(wait1_ms, 3),
                            "proc_decision_ms": round(proc1_ms, 3),
                            "urgent_alert_latency_ms": round(fin1_ms - t_gen_ms, 3)
                            if is_alert
                            else "",
                            "reached_cloud": int(reached_cloud),
                            "cloud_e2e_ms": round(cloud_total_ms, 3)
                            if cloud_total_ms is not None
                            else "",
                        }
                    )

        node_rows: list[dict[str, Any]] = []
        edge_utils: list[float] = []
        fog_util = 0.0
        cloud_util = 0.0

        for nid in sorted(self.nodes):
            node = self.nodes[nid]
            if node["tier"] == "sensor":
                continue
            offered_busy_ms = self.node_busy_ms[nid]
            offered_util_pct = (offered_busy_ms / horizon_ms) * 100.0
            active_util_pct = min(100.0, offered_util_pct)
            row = {
                "scenario_id": self.scenario.scenario_id,
                "node": node["model"],
                "tier": node["tier"],
                "ipt": node["IPT"],
                "served_ops": self.node_served_ops[nid],
                "busy_ms": round(offered_busy_ms, 2),
                "utilization_pct": round(active_util_pct, 2),
                "offered_load_pct": round(offered_util_pct, 2),
                "max_queue_wait_ms": round(self.node_max_wait_ms[nid], 2),
                "queued_events": self.node_queued_events[nid],
            }
            node_rows.append(row)
            if node["tier"] == "edge":
                edge_utils.append(active_util_pct)
            elif node["tier"] == "fog":
                fog_util = active_util_pct
            elif node["tier"] == "cloud":
                cloud_util = active_util_pct

        mean_alert_ms = sum(urgent_latencies_ms) / len(urgent_latencies_ms) if urgent_latencies_ms else 0.0
        p95_alert_ms = _percentile(urgent_latencies_ms, 95.0)
        mean_net_ms = sum(urgent_net_ms) / len(urgent_net_ms) if urgent_net_ms else 0.0
        mean_queue_ms = sum(urgent_queue_ms) / len(urgent_queue_ms) if urgent_queue_ms else 0.0
        mean_proc_ms = sum(urgent_proc_ms) / len(urgent_proc_ms) if urgent_proc_ms else 0.0
        mean_cloud_e2e_ms = sum(cloud_e2e_latencies_ms) / len(cloud_e2e_latencies_ms) if cloud_e2e_latencies_ms else 0.0
        cloud_reduction_pct = (1.0 - (messages_to_cloud / total_generated)) * 100.0 if total_generated > 0 else 0.0

        summary = {
            "scenario_id": self.scenario.scenario_id,
            "title": self.scenario.title,
            "engine": "fallback_discrete_event",
            "total_collars": self.scenario.total_collars,
            "sim_duration_sec": self.cfg.sim_duration_sec,
            "total_messages_generated": total_generated,
            "total_urgent_alerts": total_alerts,
            "messages_reaching_cloud": messages_to_cloud,
            "cloud_traffic_reduction_pct": round(cloud_reduction_pct, 2),
            "urgent_alert_mean_ms": round(mean_alert_ms, 3),
            "urgent_alert_p95_ms": round(p95_alert_ms, 3),
            "alert_network_delay_ms": round(mean_net_ms, 3),
            "alert_queue_delay_ms": round(mean_queue_ms, 3),
            "alert_proc_time_ms": round(mean_proc_ms, 3),
            "cloud_batch_e2e_mean_ms": round(mean_cloud_e2e_ms, 3),
            "edge_utilization_pct": round(sum(edge_utils) / len(edge_utils) if edge_utils else 0.0, 2),
            "fog_utilization_pct": round(fog_util, 2),
            "cloud_utilization_pct": round(cloud_util, 2),
        }

        return {
            "summary": summary,
            "nodes": node_rows,
            "events": events_sample,
        }

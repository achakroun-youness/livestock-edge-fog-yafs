"""Summarize Docker container pipeline metrics, compare runs, and export YAFS calibration."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
import sys
from typing import Any


def percentile(values: list[float], p: float) -> float:
    """Linear-interpolated percentile for p in [0, 100]."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (p / 100.0) * (len(ordered) - 1)
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return ordered[low]
    frac = rank - low
    return ordered[low] * (1.0 - frac) + ordered[high] * frac


def compute_stats(values: list[float]) -> dict[str, float]:
    if not values:
        return {"mean": 0.0, "median": 0.0, "p95": 0.0, "max": 0.0}
    return {
        "mean": round(statistics.mean(values), 4),
        "median": round(statistics.median(values), 4),
        "p95": round(percentile(values, 95.0), 4),
        "max": round(max(values), 4),
    }


def summarize_csv(csv_path: str) -> dict[str, Any]:
    """Read metrics.csv and return structured summary statistics + YAFS bridge vector."""
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"Metrics CSV not found: {csv_path}")

    edge_ms: list[float] = []
    fog_ms: list[float] = []
    cloud_batch_ms: list[float] = []
    cloud_rec_ms: list[float] = []
    e2e_ms: list[float] = []
    payload_bytes: list[float] = []
    raw_bytes: list[float] = []
    batch_sizes: list[float] = []
    batches: set[str] = set()
    collars: set[str] = set()
    alerts_count = 0

    with open(csv_path, "r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            batches.add(row["batch_id"])
            collars.add(row["collar_id"])
            if int(float(row.get("is_alert", 0))) == 1:
                alerts_count += 1
            edge_ms.append(float(row["edge_proc_ms"]))
            fog_ms.append(float(row["fog_proc_ms"]))
            cloud_batch_ms.append(float(row["cloud_proc_ms"]))
            cloud_rec_ms.append(float(row["cloud_proc_per_record_ms"]))
            e2e_ms.append(float(row["end_to_end_ms"]))
            payload_bytes.append(float(row["payload_bytes"]))
            raw_bytes.append(float(row["raw_frame_bytes"]))
            batch_sizes.append(float(row["batch_size"]))

    total = len(edge_ms)
    if total == 0:
        raise ValueError(f"Metrics CSV is empty: {csv_path}")

    alert_rate = alerts_count / total
    avg_batch_size = statistics.mean(batch_sizes)
    avg_payload = statistics.mean(payload_bytes)
    avg_raw = statistics.mean(raw_bytes)
    est_telem_bytes = max(120, int(round(avg_payload / max(1.0, avg_batch_size))))

    return {
        "source_csv": os.path.abspath(csv_path),
        "label": os.path.basename(csv_path),
        "total_records": total,
        "unique_batches": len(batches),
        "unique_collars": len(collars),
        "alert_records": alerts_count,
        "alert_rate": round(alert_rate, 4),
        "avg_batch_size": round(avg_batch_size, 2),
        "edge_proc_ms": compute_stats(edge_ms),
        "fog_proc_ms": compute_stats(fog_ms),
        "cloud_proc_ms": compute_stats(cloud_batch_ms),
        "cloud_proc_per_record_ms": compute_stats(cloud_rec_ms),
        "end_to_end_ms": compute_stats(e2e_ms),
        "payload_bytes": compute_stats(payload_bytes),
        "raw_frame_bytes": compute_stats(raw_bytes),
        "yafs_calibration": {
            "edge_proc_ms": max(0.5, compute_stats(edge_ms)["mean"]),
            "fog_proc_ms": max(0.5, compute_stats(fog_ms)["mean"]),
            "cloud_proc_ms": max(1.0, compute_stats(cloud_batch_ms)["mean"]),
            "cloud_proc_per_record_ms": max(0.5, compute_stats(cloud_rec_ms)["mean"]),
            "raw_frame_bytes": int(round(avg_raw)),
            "telemetry_payload_bytes": est_telem_bytes,
            "cloud_batch_payload_bytes": int(round(avg_payload)),
            "batch_size": max(1, int(round(avg_batch_size))),
            "alert_probability": round(max(0.01, min(0.95, alert_rate)), 4),
        },
    }


def print_summary(summary: dict[str, Any]) -> None:
    print("=" * 72)
    print("Docker Pipeline Measurement Summary")
    print("=" * 72)
    print(f"Source CSV      : {summary['source_csv']}")
    print(
        f"Records / Batch : {summary['total_records']} records across "
        f"{summary['unique_batches']} batches (avg batch={summary['avg_batch_size']})"
    )
    print(
        f"Collars / Alerts: {summary['unique_collars']} collars | "
        f"{summary['alert_records']} alert rows ({summary['alert_rate']*100:.1f}%)"
    )
    print("-" * 72)
    print(f"{'Metric':<28} {'Mean':>10} {'Median':>10} {'P95':>10} {'Max':>10}")
    print("-" * 72)
    for key, label in [
        ("edge_proc_ms", "edge_proc_ms"),
        ("fog_proc_ms", "fog_proc_ms"),
        ("cloud_proc_ms", "cloud_proc_ms (batch)"),
        ("cloud_proc_per_record_ms", "cloud_proc_ms (per-rec)"),
        ("end_to_end_ms", "end_to_end_ms"),
        ("payload_bytes", "payload_bytes (batch)"),
        ("raw_frame_bytes", "raw_frame_bytes (BLE)"),
    ]:
        s = summary[key]
        print(
            f"{label:<28} {s['mean']:>10.3f} {s['median']:>10.3f} "
            f"{s['p95']:>10.3f} {s['max']:>10.3f}"
        )
    print("-" * 72)
    print("YAFS Calibration Bridge Vector:")
    print(json.dumps(summary["yafs_calibration"], indent=2))
    print("=" * 72)


def print_comparison(base: dict[str, Any], other: dict[str, Any]) -> None:
    print("=" * 76)
    print(f"Docker Comparison: {base['label']}  vs.  {other['label']}")
    print("=" * 76)
    print(
        f"{'Metric':<30} {base['label']:>14} {other['label']:>14} {'Delta':>14}"
    )
    print("-" * 76)
    rows = [
        ("edge_proc_ms (mean)", base["edge_proc_ms"]["mean"], other["edge_proc_ms"]["mean"], "ms"),
        ("fog_proc_ms (mean)", base["fog_proc_ms"]["mean"], other["fog_proc_ms"]["mean"], "ms"),
        ("cloud_proc_ms (batch mean)", base["cloud_proc_ms"]["mean"], other["cloud_proc_ms"]["mean"], "ms"),
        ("end_to_end_ms (mean)", base["end_to_end_ms"]["mean"], other["end_to_end_ms"]["mean"], "ms"),
        ("end_to_end_ms (P95)", base["end_to_end_ms"]["p95"], other["end_to_end_ms"]["p95"], "ms"),
        ("payload_bytes (mean)", base["payload_bytes"]["mean"], other["payload_bytes"]["mean"], "B"),
    ]
    for name, v1, v2, unit in rows:
        diff = v2 - v1
        sign = "+" if diff >= 0 else ""
        print(
            f"{name:<30} {v1:>11.2f} {unit:<2} {v2:>11.2f} {unit:<2} {sign}{diff:>10.2f} {unit}"
        )
    print("=" * 76)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Summarize/compare Docker metrics CSVs and export YAFS calibration JSON."
    )
    parser.add_argument(
        "csv_path",
        nargs="?",
        default="results/metrics.csv",
        help="Primary metrics CSV (default: results/metrics.csv)",
    )
    parser.add_argument(
        "compare_csv",
        nargs="?",
        default=None,
        help="Optional second metrics CSV for side-by-side comparison",
    )
    parser.add_argument(
        "--export-yafs",
        default=None,
        help="Optional output JSON path for YAFS calibrated parameters",
    )
    args = parser.parse_args()

    try:
        primary = summarize_csv(args.csv_path)
    except (FileNotFoundError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print_summary(primary)

    if args.compare_csv:
        try:
            secondary = summarize_csv(args.compare_csv)
        except (FileNotFoundError, ValueError) as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
        print()
        print_summary(secondary)
        print()
        print_comparison(primary, secondary)

    if args.export_yafs:
        out_dir = os.path.dirname(args.export_yafs)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.export_yafs, "w", encoding="utf-8") as fh:
            json.dump(primary["yafs_calibration"], fh, indent=2)
        print(f"Exported YAFS calibration JSON -> {args.export_yafs}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Generate Comparison Tables, Markdown Report, and Charts from YAFS Results."""

from __future__ import annotations

import argparse
import csv
import html
import os
import sys


def load_summary(summary_csv: str) -> list[dict[str, str]]:
    if not os.path.exists(summary_csv):
        raise FileNotFoundError(f"Missing summary CSV: {summary_csv}")
    with open(summary_csv, "r", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _write_svg_grouped_bar(
    out_path: str,
    title: str,
    y_label: str,
    categories: list[str],
    series: list[tuple[str, str, list[float]]],
    log_note: str = "",
) -> None:
    width, height = 820, 440
    pad_l, pad_r, pad_t, pad_b = 80, 30, 60, 95
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    all_vals = [v for _, _, vals in series for v in vals]
    max_val = max(all_vals) if all_vals and max(all_vals) > 0 else 1.0
    max_val *= 1.12

    n_cat = max(1, len(categories))
    n_ser = max(1, len(series))
    group_w = plot_w / n_cat
    bar_w = min(42.0, (group_w * 0.72) / n_ser)
    group_inner_w = bar_w * n_ser

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#0f172a"/>',
        f'<text x="{width/2}" y="28" fill="#f8fafc" font-family="sans-serif" font-size="16" font-weight="bold" text-anchor="middle">{html.escape(title)}</text>',
    ]
    if log_note:
        lines.append(
            f'<text x="{width/2}" y="46" fill="#94a3b8" font-family="sans-serif" font-size="11" text-anchor="middle">{html.escape(log_note)}</text>'
        )

    for i in range(6):
        frac = i / 5.0
        val = max_val * frac
        y = pad_t + plot_h * (1.0 - frac)
        lines.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{pad_l + plot_w}" y2="{y:.1f}" stroke="#334155" stroke-width="1"/>'
        )
        lines.append(
            f'<text x="{pad_l - 8}" y="{y + 4:.1f}" fill="#94a3b8" font-family="sans-serif" font-size="11" text-anchor="end">{val:.1f}</text>'
        )

    lines.append(
        f'<text x="20" y="{pad_t + plot_h/2}" fill="#cbd5e1" font-family="sans-serif" font-size="12" text-anchor="middle" transform="rotate(-90 20 {pad_t + plot_h/2})">{html.escape(y_label)}</text>'
    )

    for c_idx, cat in enumerate(categories):
        gx = pad_l + c_idx * group_w + (group_w - group_inner_w) / 2.0
        for s_idx, (_sname, color, vals) in enumerate(series):
            val = vals[c_idx]
            bh = (val / max_val) * plot_h
            bx = gx + s_idx * bar_w
            by = pad_t + plot_h - bh
            lines.append(
                f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w - 3:.1f}" height="{max(1.0, bh):.1f}" fill="{color}" rx="3"/>'
            )
            lines.append(
                f'<text x="{bx + (bar_w - 3)/2:.1f}" y="{by - 5:.1f}" fill="#e2e8f0" font-family="sans-serif" font-size="10" text-anchor="middle">{val:.1f}</text>'
            )
        cx = pad_l + c_idx * group_w + group_w / 2.0
        lines.append(
            f'<text x="{cx:.1f}" y="{pad_t + plot_h + 22}" fill="#e2e8f0" font-family="sans-serif" font-size="11" text-anchor="middle">{html.escape(cat)}</text>'
        )

    lx = pad_l
    ly = height - 28
    for sname, color, _vals in series:
        lines.append(f'<rect x="{lx}" y="{ly - 10}" width="12" height="12" fill="{color}" rx="2"/>')
        lines.append(
            f'<text x="{lx + 17}" y="{ly}" fill="#cbd5e1" font-family="sans-serif" font-size="11">{html.escape(sname)}</text>'
        )
        lx += max(110, len(sname) * 8 + 30)

    lines.append("</svg>")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def _write_svg_placement_topology(
    rows: list[dict[str, str]],
    out_path: str,
) -> None:
    """Render a 2x2 visual Edge-Fog-Cloud service placement diagram for Scenarios A-D."""
    by_id = {r["scenario_id"]: r for r in rows}
    width, height = 1160, 740

    panels = [
        {
            "id": "A_Cloud_Only",
            "title": "Scenario A: Cloud-Only",
            "subtitle": "All services placed on Cloud_0",
            "x": 25,
            "y": 65,
            "decision": "cloud",
            "agg": "cloud",
            "badge": ("Cloud Bottleneck", "#dc2626"),
        },
        {
            "id": "B_Fog_Based",
            "title": "Scenario B: Fog-Based",
            "subtitle": "Decision + Aggregator on Fog_0",
            "x": 595,
            "y": 65,
            "decision": "fog",
            "agg": "fog",
            "badge": ("95% Less WAN Traffic", "#d97706"),
        },
        {
            "id": "C_Edge_Fog_Cloud",
            "title": "Scenario C: Edge-Fog-Cloud (= Docker Setup)",
            "subtitle": "Decision on Edge_0/1, Agg on Fog_0, Analytics on Cloud_0",
            "x": 25,
            "y": 400,
            "decision": "edge",
            "agg": "fog",
            "badge": ("OPTIMAL = DOCKER", "#16a34a"),
        },
        {
            "id": "D_Stress_10x",
            "title": "Scenario D: 10x Stress (Same Placement as C)",
            "subtitle": "10x collar load saturates Edge_0/1 (0.25 CPU)",
            "x": 595,
            "y": 400,
            "decision": "edge",
            "agg": "fog",
            "badge": ("EDGE SATURATED", "#9333ea"),
        },
    ]

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#0f172a"/>',
        f'<text x="{width/2}" y="30" fill="#f8fafc" font-family="sans-serif" font-size="19" font-weight="bold" text-anchor="middle">YAFS Module Placement &amp; Topology Comparison (Scenarios A–D)</text>',
        f'<text x="{width/2}" y="50" fill="#94a3b8" font-family="sans-serif" font-size="12" text-anchor="middle">Scenario C in YAFS mirrors the real Docker deployment: Decision on Edge, Aggregation on Fog, Analytics on Cloud</text>',
    ]

    for p in panels:
        px, py = p["x"], p["y"]
        pw, ph = 540, 315
        row = by_id.get(p["id"], {})
        collars = row.get("total_collars", "-")
        alert_ms = float(row.get("urgent_alert_mean_ms", 0.0))
        wan_cut = float(row.get("cloud_traffic_reduction_pct", 0.0))
        e_util = float(row.get("edge_utilization_pct", 0.0))
        f_util = float(row.get("fog_utilization_pct", 0.0))
        c_util = float(row.get("cloud_utilization_pct", 0.0))

        b_txt, b_col = p["badge"]
        border_col = "#22c55e" if p["id"] == "C_Edge_Fog_Cloud" else "#334155"
        lines.append(
            f'<rect x="{px}" y="{py}" width="{pw}" height="{ph}" rx="10" fill="#1e293b" stroke="{border_col}" stroke-width="2"/>'
        )
        lines.append(
            f'<text x="{px + 14}" y="{py + 24}" fill="#f8fafc" font-family="sans-serif" font-size="14" font-weight="bold">{html.escape(p["title"])}</text>'
        )
        lines.append(
            f'<text x="{px + 14}" y="{py + 42}" fill="#94a3b8" font-family="sans-serif" font-size="11">{html.escape(p["subtitle"])}</text>'
        )
        lines.append(
            f'<rect x="{px + pw - 146}" y="{py + 10}" width="134" height="22" rx="11" fill="{b_col}"/>'
        )
        lines.append(
            f'<text x="{px + pw - 79}" y="{py + 25}" fill="#ffffff" font-family="sans-serif" font-size="10" font-weight="bold" text-anchor="middle">{html.escape(b_txt)}</text>'
        )

        # Tier boxes inside panel with 34px gaps for clean stacked link labels
        tiers = [
            ("Sensor", px + 14, 92, None, "Sensors", f"{collars} collars", "#475569"),
            ("Edge_0/1", px + 140, 106, e_util, "Edge_0 / Edge_1", f"0.25 CPU | {e_util:.0f}%", "#ef4444" if e_util >= 95 else "#0284c7"),
            ("Fog_0", px + 280, 106, f_util, "Fog_0 (Hub)", f"0.50 CPU | {f_util:.0f}%", "#ef4444" if f_util >= 95 else "#d97706"),
            ("Cloud_0", px + 420, 106, c_util, "Cloud_0", f"1.00 CPU | {c_util:.0f}%", "#ef4444" if c_util >= 95 else "#6366f1"),
        ]

        # Connecting links with 2-line latency labels
        links = [
            (px + 106, px + 140, "BLE", "2ms"),
            (px + 246, px + 280, "LAN", "8ms"),
            (px + 386, px + 420, "WAN", "65ms"),
        ]
        ny, nh = py + 62, 178
        for lx0, lx1, lbl1, lbl2 in links:
            ym = ny + nh / 2 + 12
            lines.append(f'<line x1="{lx0}" y1="{ym}" x2="{lx1}" y2="{ym}" stroke="#64748b" stroke-width="2"/>')
            lines.append(
                f'<text x="{(lx0 + lx1)/2}" y="{ym - 18}" fill="#cbd5e1" font-family="sans-serif" font-size="8.5" font-weight="bold" text-anchor="middle">{lbl1}</text>'
            )
            lines.append(
                f'<text x="{(lx0 + lx1)/2}" y="{ym - 7}" fill="#94a3b8" font-family="sans-serif" font-size="8.5" text-anchor="middle">{lbl2}</text>'
            )

        for key, tx, tw, _util, tname, tsub, tcol in tiers:
            lines.append(
                f'<rect x="{tx}" y="{ny}" width="{tw}" height="{nh}" rx="8" fill="#0f172a" stroke="{tcol}" stroke-width="1.5"/>'
            )
            lines.append(
                f'<text x="{tx + tw/2}" y="{ny + 18}" fill="#f1f5f9" font-family="sans-serif" font-size="11" font-weight="bold" text-anchor="middle">{html.escape(tname)}</text>'
            )
            lines.append(
                f'<text x="{tx + tw/2}" y="{ny + 33}" fill="#94a3b8" font-family="sans-serif" font-size="9.5" text-anchor="middle">{html.escape(tsub)}</text>'
            )

            # Place module pills inside node
            mods: list[tuple[str, str]] = []
            if key == "Sensor":
                mods.append(("Collar Emit", "#334155"))
            if (key == "Edge_0/1" and p["decision"] == "edge") or (key == "Fog_0" and p["decision"] == "fog") or (key == "Cloud_0" and p["decision"] == "cloud"):
                mods.append(("Decision", "#16a34a"))
            if (key == "Fog_0" and p["agg"] == "fog") or (key == "Cloud_0" and p["agg"] == "cloud"):
                mods.append(("Aggregator", "#d97706"))
            if key == "Cloud_0":
                mods.append(("CloudAnalytics", "#2563eb"))

            my = ny + 50
            for mname, mcol in mods:
                lines.append(
                    f'<rect x="{tx + 8}" y="{my}" width="{tw - 16}" height="28" rx="6" fill="{mcol}"/>'
                )
                lines.append(
                    f'<text x="{tx + tw/2}" y="{my + 18}" fill="#ffffff" font-family="sans-serif" font-size="10.5" font-weight="bold" text-anchor="middle">{mname}</text>'
                )
                my += 36

        # Footer metrics bar
        fy = py + 255
        lines.append(
            f'<rect x="{px + 16}" y="{fy}" width="{pw - 32}" height="42" rx="6" fill="#0f172a" stroke="#334155" stroke-width="1"/>'
        )
        lines.append(
            f'<text x="{px + 28}" y="{fy + 17}" fill="#e2e8f0" font-family="sans-serif" font-size="11">Urgent Alert Mean: <tspan font-weight="bold" fill="#38bdf8">{alert_ms:,.2f} ms</tspan>   |   WAN Traffic Cut: <tspan font-weight="bold" fill="#4ade80">{wan_cut:.1f}%</tspan></text>'
        )
        lines.append(
            f'<text x="{px + 28}" y="{fy + 34}" fill="#94a3b8" font-family="sans-serif" font-size="10.5">CPU Util: Edge {e_util:.1f}%  •  Fog {f_util:.1f}%  •  Cloud {c_util:.1f}%</text>'
        )

    lines.append("</svg>")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def generate_charts(rows: list[dict[str, str]], output_dir: str) -> list[str]:
    categories = [r["scenario_id"] for r in rows]
    net_ms = [float(r["alert_network_delay_ms"]) for r in rows]
    queue_ms = [float(r["alert_queue_delay_ms"]) for r in rows]
    proc_ms = [float(r["alert_proc_time_ms"]) for r in rows]
    mean_ms = [float(r["urgent_alert_mean_ms"]) for r in rows]

    edge_util = [float(r["edge_utilization_pct"]) for r in rows]
    fog_util = [float(r["fog_utilization_pct"]) for r in rows]
    cloud_util = [float(r["cloud_utilization_pct"]) for r in rows]

    cloud_msgs = [float(r["messages_reaching_cloud"]) for r in rows]
    gen_msgs = [float(r["total_messages_generated"]) for r in rows]

    created: list[str] = []

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(9, 5))
        bars = ax.bar(categories, mean_ms, color=["#ef4444", "#f59e0b", "#22c55e", "#a855f7"])
        ax.set_yscale("log")
        ax.set_ylabel("Mean Urgent Alert Latency (ms, log scale)")
        ax.set_title("Urgent Alert Latency Across Scenarios A-D")
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        for bar, val in zip(bars, mean_ms):
            ax.text(
                bar.get_x() + bar.get_width() / 2.0,
                val * 1.15,
                f"{val:.1f} ms",
                ha="center",
                va="bottom",
                fontsize=9,
            )
        p1 = os.path.join(output_dir, "alert_latency_breakdown.png")
        fig.tight_layout()
        fig.savefig(p1, dpi=150)
        plt.close(fig)
        created.append(p1)

        fig, ax = plt.subplots(figsize=(9, 5))
        x = list(range(len(categories)))
        w = 0.25
        ax.bar([i - w for i in x], edge_util, width=w, label="Edge (%)", color="#38bdf8")
        ax.bar(x, fog_util, width=w, label="Fog (%)", color="#f59e0b")
        ax.bar([i + w for i in x], cloud_util, width=w, label="Cloud (%)", color="#ef4444")
        ax.set_xticks(x)
        ax.set_xticklabels(categories)
        ax.set_ylim(0, 110)
        ax.set_ylabel("Node CPU Utilization (%)")
        ax.set_title("Tier CPU Utilization by Placement Scenario")
        ax.legend()
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        p2 = os.path.join(output_dir, "node_utilization.png")
        fig.tight_layout()
        fig.savefig(p2, dpi=150)
        plt.close(fig)
        created.append(p2)

        fig, ax = plt.subplots(figsize=(9, 5))
        ax.bar([i - 0.18 for i in x], gen_msgs, width=0.35, label="Total Sensor Frames", color="#64748b")
        ax.bar([i + 0.18 for i in x], cloud_msgs, width=0.35, label="Messages Reaching Cloud", color="#22c55e")
        ax.set_xticks(x)
        ax.set_xticklabels(categories)
        ax.set_ylabel("Message Count (60s window)")
        ax.set_title("Fog Batching Effect on Cloud Message Volume")
        ax.legend()
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        p3 = os.path.join(output_dir, "cloud_messages_reduction.png")
        fig.tight_layout()
        fig.savefig(p3, dpi=150)
        plt.close(fig)
        created.append(p3)

        p4 = os.path.join(output_dir, "placement_topology.svg")
        _write_svg_placement_topology(rows, p4)
        created.append(p4)
        return created
    except ImportError:
        pass

    p1 = os.path.join(output_dir, "alert_latency_breakdown.svg")
    _write_svg_grouped_bar(
        p1,
        title="Urgent Alert Latency Breakdown (Network + Queue + Proc)",
        y_label="Latency (ms)",
        categories=categories,
        series=[
            ("Total Mean (ms)", "#38bdf8", mean_ms),
            ("Network (ms)", "#22c55e", net_ms),
            ("Queue Wait (ms)", "#ef4444", queue_ms),
            ("CPU Proc (ms)", "#f59e0b", proc_ms),
        ],
        log_note="Generated via stdlib SVG renderer (install matplotlib for PNG output)",
    )
    created.append(p1)

    p2 = os.path.join(output_dir, "node_utilization.svg")
    _write_svg_grouped_bar(
        p2,
        title="Tier CPU Utilization by Placement Scenario (%)",
        y_label="Utilization (%)",
        categories=categories,
        series=[
            ("Edge Util %", "#38bdf8", edge_util),
            ("Fog Util %", "#f59e0b", fog_util),
            ("Cloud Util %", "#ef4444", cloud_util),
        ],
    )
    created.append(p2)

    p3 = os.path.join(output_dir, "cloud_messages_reduction.svg")
    _write_svg_grouped_bar(
        p3,
        title="Sensor Frames vs. Messages Reaching Cloud",
        y_label="Message Count",
        categories=categories,
        series=[
            ("Total Sensor Frames", "#64748b", gen_msgs),
            ("Messages to Cloud", "#22c55e", cloud_msgs),
        ],
    )
    created.append(p3)

    p4 = os.path.join(output_dir, "placement_topology.svg")
    _write_svg_placement_topology(rows, p4)
    created.append(p4)
    return created


def write_markdown_report(
    rows: list[dict[str, str]],
    charts: list[str],
    output_dir: str,
) -> str:
    report_path = os.path.join(output_dir, "comparison_report.md")
    lines = [
        "# YAFS Simulation Comparison Report (Scenarios A–D)",
        "",
        "| Scenario | Collars | Alert Mean (ms) | Alert P95 (ms) | Net / Queue / Proc (ms) | Cloud Msgs | Cloud Reduction | Edge Util | Fog Util | Cloud Util |",
        "|---|---:|---:|---:|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        nqp = (
            f"{float(r['alert_network_delay_ms']):.1f} / "
            f"{float(r['alert_queue_delay_ms']):.1f} / "
            f"{float(r['alert_proc_time_ms']):.1f}"
        )
        lines.append(
            f"| {r['scenario_id']} | {r['total_collars']} | "
            f"{float(r['urgent_alert_mean_ms']):.2f} | "
            f"{float(r['urgent_alert_p95_ms']):.2f} | "
            f"{nqp} | {r['messages_reaching_cloud']} | "
            f"{float(r['cloud_traffic_reduction_pct']):.1f}% | "
            f"{float(r['edge_utilization_pct']):.1f}% | "
            f"{float(r['fog_utilization_pct']):.1f}% | "
            f"{float(r['cloud_utilization_pct']):.1f}% |"
        )

    red_pct = (
        float(rows[2]["cloud_traffic_reduction_pct"])
        if len(rows) > 2
        else float(rows[-1]["cloud_traffic_reduction_pct"])
    )
    lines.extend(
        [
            "",
            "## Key Architectural Observations",
            "- **Scenario C < B < A on Urgent Alert Latency:** Moving anomaly detection from Cloud (WAN 65ms + LAN 8ms) to Fog (LAN 8ms) and finally to Edge (BLE 2ms) eliminates WAN and LAN hops on the urgent alert path.",
            f"- **Fog Batching Cuts Cloud Traffic by {red_pct:.1f}%:** Scenarios B, C, and D aggregate telemetry records at the Fog before HTTP POST (`cloud_traffic_reduction_pct` = {red_pct:.1f}%) compared to unbatched Scenario A.",
            "- **Scenario D (10x Stress) Demonstrates Edge Saturation:** Increasing collar density 10x drives constrained Edge gateways (`0.25 CPU`) above capacity (`>=95%` active utilization), causing queue wait times to dominate urgent alert latency and motivating adaptive Fog/Cloud offloading.",
            "",
            "## Generated Charts",
        ]
    )
    for ch in charts:
        lines.append(f"- `{os.path.basename(ch)}`")

    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return report_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Plot and summarize YAFS scenario results.")
    parser.add_argument("--input-dir", default="results/yafs")
    args = parser.parse_args()

    summary_csv = os.path.join(args.input_dir, "scenario_summary.csv")
    try:
        rows = load_summary(summary_csv)
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    charts = generate_charts(rows, args.input_dir)
    report_path = write_markdown_report(rows, charts, args.input_dir)

    print(f"Generated report -> {report_path}")
    for ch in charts:
        print(f"Generated chart  -> {ch}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

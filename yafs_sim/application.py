"""Livestock Collar Monitoring Application DAG for YAFS."""

from __future__ import annotations

from typing import Any

from config import CalibratedConfig


def get_application_spec(cfg: CalibratedConfig, fog_batching: bool = True) -> dict[str, Any]:
    """Return a neutral application DAG specification shared by YAFS and fallback."""
    cloud_selectivity = (1.0 / cfg.batch_size) if fog_batching else 1.0
    cloud_bytes = cfg.cloud_batch_payload_bytes if fog_batching else cfg.telemetry_payload_bytes

    return {
        "name": "LivestockCollarApp",
        "modules": {
            "Sensor": {"type": "SOURCE"},
            "Decision": {"type": "MODULE", "instructions": cfg.decision_instructions, "RAM": 32},
            "Aggregator": {"type": "MODULE", "instructions": cfg.aggregator_instructions, "RAM": 64},
            "CloudAnalytics": {"type": "MODULE", "instructions": cfg.cloud_instructions, "RAM": 128},
            "AlertSink": {"type": "SINK"},
        },
        "messages": {
            "M.RAW": {
                "src": "Sensor",
                "dst": "Decision",
                "instructions": cfg.decision_instructions,
                "bytes": cfg.raw_frame_bytes,
            },
            "M.ALERT": {
                "src": "Decision",
                "dst": "AlertSink",
                "instructions": 1.0,
                "bytes": cfg.alert_payload_bytes,
                "p": cfg.alert_probability,
            },
            "M.TELEM": {
                "src": "Decision",
                "dst": "Aggregator",
                "instructions": cfg.aggregator_instructions,
                "bytes": cfg.telemetry_payload_bytes,
                "p": 1.0,
            },
            "M.CLOUD_BATCH": {
                "src": "Aggregator",
                "dst": "CloudAnalytics",
                "instructions": cfg.cloud_instructions,
                "bytes": cloud_bytes,
                "p": cloud_selectivity,
            },
        },
    }


def build_yafs_application(cfg: CalibratedConfig, fog_batching: bool = True):
    """Build a native `yafs.application.Application` object when yafs is installed."""
    from yafs.application import Application, Message, fractional_selectivity

    spec = get_application_spec(cfg, fog_batching=fog_batching)
    app = Application(name=spec["name"])
    app.set_modules(
        {
            "Sensor": {"Type": Application.TYPE_SOURCE},
            "Decision": {"RAM": spec["modules"]["Decision"]["RAM"], "Type": Application.TYPE_MODULE},
            "Aggregator": {"RAM": spec["modules"]["Aggregator"]["RAM"], "Type": Application.TYPE_MODULE},
            "CloudAnalytics": {"RAM": spec["modules"]["CloudAnalytics"]["RAM"], "Type": Application.TYPE_MODULE},
        }
    )

    m_raw = Message("M.RAW", "Sensor", "Decision", instructions=spec["messages"]["M.RAW"]["instructions"], bytes=spec["messages"]["M.RAW"]["bytes"])
    m_alert = Message("M.ALERT", "Decision", "AlertSink", instructions=1.0, bytes=spec["messages"]["M.ALERT"]["bytes"])
    m_telem = Message("M.TELEM", "Decision", "Aggregator", instructions=spec["messages"]["M.TELEM"]["instructions"], bytes=spec["messages"]["M.TELEM"]["bytes"])
    m_cloud = Message("M.CLOUD_BATCH", "Aggregator", "CloudAnalytics", instructions=spec["messages"]["M.CLOUD_BATCH"]["instructions"], bytes=spec["messages"]["M.CLOUD_BATCH"]["bytes"])

    app.add_source_messages(m_raw)
    app.add_service_module("Decision", m_raw, m_alert, fractional_selectivity, threshold=cfg.alert_probability)
    app.add_service_module("Decision", m_raw, m_telem, fractional_selectivity, threshold=1.0)
    app.add_service_module("Aggregator", m_telem, m_cloud, fractional_selectivity, threshold=spec["messages"]["M.CLOUD_BATCH"]["p"])
    app.add_service_module("CloudAnalytics", m_cloud)
    return app

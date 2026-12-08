"""Cloud Analytics HTTP Service & Cloud Analytics Hub Dashboard.

Exposes:
  - `GET /`            : Cloud Analytics Hub web dashboard (`http://localhost:5002`)
  - `GET /api/summary` : Aggregated herd & pipeline latency JSON
  - `GET /api/export.csv` : Download raw `metrics.csv`
  - `GET /health`      : Container healthcheck
  - `POST /ingest`     : Batch ingestion endpoint from `fog-farm-hub`
"""

from __future__ import annotations

import logging
import os

from flask import Flask, jsonify, render_template, request, send_file
from waitress import serve

from analytics import CloudAnalyticsEngine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [CLOUD-ANALYTICS] %(levelname)s %(message)s",
)
logger = logging.getLogger("cloud-analytics")


def create_app(engine: CloudAnalyticsEngine) -> Flask:
    app = Flask(__name__, template_folder="templates")

    @app.get("/")
    def index():
        return render_template("cloud_dashboard.html")

    @app.get("/api/summary")
    def api_summary():
        return jsonify(engine.get_dashboard_summary())

    @app.get("/api/export.csv")
    def api_export_csv():
        if not os.path.exists(engine.results_csv):
            return jsonify({"error": "metrics.csv not created yet"}), 404
        return send_file(
            engine.results_csv,
            mimetype="text/csv",
            as_attachment=True,
            download_name="metrics.csv",
        )

    @app.get("/health")
    def health():
        return jsonify({"status": "ok", "results_csv": engine.results_csv})

    @app.post("/ingest")
    def ingest():
        raw_body = request.get_data() or b""
        payload_bytes = len(raw_body)
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "Invalid JSON body"}), 400

        result = engine.process_batch(payload, payload_bytes=payload_bytes)
        logger.info(
            "Ingested batch=%s records=%d cloud_proc=%.3fms (%dB)",
            result["batch_id"],
            result["processed"],
            result["cloud_proc_ms"],
            payload_bytes,
        )
        return jsonify(result), 200

    return app


def main() -> None:
    port = int(os.getenv("PORT", "5002"))
    results_csv = os.getenv("RESULTS_CSV", "/results/metrics.csv")
    work_iterations = int(os.getenv("ANALYTICS_WORK_ITERATIONS", "2500"))

    engine = CloudAnalyticsEngine(
        results_csv=results_csv,
        work_iterations=work_iterations,
    )
    app = create_app(engine)
    logger.info(
        "Cloud Analytics Hub listening on 0.0.0.0:%d -> writing %s",
        port,
        results_csv,
    )
    serve(app, host="0.0.0.0", port=port, threads=4)


if __name__ == "__main__":
    main()

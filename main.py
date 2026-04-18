#!/usr/bin/env python3
"""
M365 Monitoring Collector
- Exposes license metrics on :8000 for Prometheus to scrape
- Pushes sign-in logs (interactive + non-interactive) to Loki
"""

import os
import time
import logging
import threading
from prometheus_client import start_http_server, Counter, Gauge

from auth import get_access_token
from signin_logs import fetch_signin_logs
from license_metrics import fetch_and_update_license_metrics
from loki_client import push_signin_logs

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("m365_collector")

# ── Config ─────────────────────────────────────────────────────────────────────
SIGNIN_INTERVAL_SECONDS = int(os.environ.get("SIGNIN_INTERVAL_SECONDS", 300))   # 5 min
LICENSE_INTERVAL_SECONDS = int(os.environ.get("LICENSE_INTERVAL_SECONDS", 3600)) # 1 hour
SIGNIN_LOOKBACK_MINUTES = int(os.environ.get("SIGNIN_LOOKBACK_MINUTES", 10))     # overlap window
PROMETHEUS_PORT = int(os.environ.get("PROMETHEUS_PORT", 8000))

# ── Collector health metrics ────────────────────────────────────────────────────
collect_errors = Counter(
    "m365_collector_errors_total",
    "Total collection errors",
    ["job"],
)
last_collect_timestamp = Gauge(
    "m365_collector_last_success_timestamp",
    "Unix timestamp of last successful collection",
    ["job"],
)


def run_signin_collection() -> None:
    logger.info("Starting sign-in log collection loop (every %ds)", SIGNIN_INTERVAL_SECONDS)
    while True:
        try:
            token = get_access_token()
            entries = fetch_signin_logs(token, lookback_minutes=SIGNIN_LOOKBACK_MINUTES)
            if entries:
                push_signin_logs(entries)
            last_collect_timestamp.labels(job="signin").set(time.time())
        except Exception as e:
            logger.error("Sign-in collection error: %s", e)
            collect_errors.labels(job="signin").inc()
        time.sleep(SIGNIN_INTERVAL_SECONDS)


def run_license_collection() -> None:
    logger.info("Starting license metric collection loop (every %ds)", LICENSE_INTERVAL_SECONDS)
    while True:
        try:
            token = get_access_token()
            fetch_and_update_license_metrics(token)
            last_collect_timestamp.labels(job="license").set(time.time())
        except Exception as e:
            logger.error("License collection error: %s", e)
            collect_errors.labels(job="license").inc()
        time.sleep(LICENSE_INTERVAL_SECONDS)


def main() -> None:
    required_env = ["AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"]
    missing = [v for v in required_env if not os.environ.get(v)]
    if missing:
        raise EnvironmentError(f"Missing required env vars: {', '.join(missing)}")

    logger.info("Starting Prometheus metrics server on :%d", PROMETHEUS_PORT)
    start_http_server(PROMETHEUS_PORT)

    # Run each collector in its own daemon thread
    signin_thread = threading.Thread(target=run_signin_collection, daemon=True, name="signin")
    license_thread = threading.Thread(target=run_license_collection, daemon=True, name="license")

    signin_thread.start()
    license_thread.start()

    logger.info("Collector running. Prometheus: :%d | Loki: %s",
                PROMETHEUS_PORT, os.environ.get("LOKI_URL", "http://localhost:3100"))

    # Keep main thread alive
    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        logger.info("Shutting down collector")


if __name__ == "__main__":
    main()

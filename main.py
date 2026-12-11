#!/usr/bin/env python3
"""
M365 Monitoring Collector
- Exposes Microsoft 365 license, sign-in, and collector health metrics on :8000 for Prometheus to scrape
"""

import os
import signal
import time
import logging
import threading
from prometheus_client import start_http_server, Counter, Gauge

from auth import get_access_token
from signin_logs import fetch_and_update_signin_metrics
from license_metrics import fetch_and_update_license_metrics

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("m365_collector")

# ── Config ─────────────────────────────────────────────────────────────────────
SIGNIN_INTERVAL_SECONDS = int(os.environ.get("SIGNIN_INTERVAL_SECONDS", 300))     # 5 min
LICENSE_INTERVAL_SECONDS = int(os.environ.get("LICENSE_INTERVAL_SECONDS", 3600))  # 1 hour
SIGNIN_LOOKBACK_MINUTES = int(os.environ.get("SIGNIN_LOOKBACK_MINUTES", 10))      # overlap window
FETCH_NON_INTERACTIVE = os.environ.get("FETCH_NON_INTERACTIVE", "true").lower() in ("1", "true", "yes")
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
collector_up = Gauge(
    "m365_collector_up",
    "Whether the last collection run succeeded (1=up, 0=down)",
    ["job"],
)

_stop_event = threading.Event()


def run_signin_collection() -> None:
    logger.info("Starting sign-in metric collection loop (every %ds)", SIGNIN_INTERVAL_SECONDS)
    while not _stop_event.is_set():
        try:
            token = get_access_token()
            fetch_and_update_signin_metrics(
                token,
                lookback_minutes=SIGNIN_LOOKBACK_MINUTES,
                fetch_non_interactive=FETCH_NON_INTERACTIVE,
            )
            last_collect_timestamp.labels(job="signin").set(time.time())
            collector_up.labels(job="signin").set(1)
        except Exception as e:
            logger.error("Sign-in collection error: %s", e)
            collect_errors.labels(job="signin").inc()
            collector_up.labels(job="signin").set(0)
        _stop_event.wait(SIGNIN_INTERVAL_SECONDS)


def run_license_collection() -> None:
    logger.info("Starting license metric collection loop (every %ds)", LICENSE_INTERVAL_SECONDS)
    while not _stop_event.is_set():
        try:
            token = get_access_token()
            fetch_and_update_license_metrics(token)
            last_collect_timestamp.labels(job="license").set(time.time())
            collector_up.labels(job="license").set(1)
        except Exception as e:
            logger.error("License collection error: %s", e)
            collect_errors.labels(job="license").inc()
            collector_up.labels(job="license").set(0)
        _stop_event.wait(LICENSE_INTERVAL_SECONDS)


def _handle_shutdown(signum: int, _frame) -> None:
    logger.info("Received signal %d, shutting down collector...", signum)
    _stop_event.set()


def main() -> None:
    required_env = ["AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"]
    missing = [v for v in required_env if not os.environ.get(v)]
    if missing:
        raise EnvironmentError(f"Missing required env vars: {', '.join(missing)}")

    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    logger.info("Starting Prometheus metrics server on :%d", PROMETHEUS_PORT)
    start_http_server(PROMETHEUS_PORT)

    signin_thread = threading.Thread(target=run_signin_collection, daemon=True, name="signin")
    license_thread = threading.Thread(target=run_license_collection, daemon=True, name="license")

    signin_thread.start()
    license_thread.start()

    logger.info("Collector running. Prometheus scrape endpoint: :%d/metrics", PROMETHEUS_PORT)

    while not _stop_event.is_set():
        _stop_event.wait(1)

    logger.info("Collector stopped cleanly")


if __name__ == "__main__":
    main()

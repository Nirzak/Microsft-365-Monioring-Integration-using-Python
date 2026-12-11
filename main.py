#!/usr/bin/env python3
"""
M365 Monitoring Collector
- Exposes Microsoft 365 licenses, sign-ins, directory/credential expiry,
  service health, usage reports, and automated workload metrics on :8000/metrics
"""

import os
import signal
import time
import logging
import threading
from typing import Callable
from prometheus_client import start_http_server, Counter, Gauge

from auth import get_access_token
from signin_logs import fetch_and_update_signin_metrics
from license_metrics import fetch_and_update_license_metrics
from directory_metrics import fetch_and_update_directory_metrics
from service_health import fetch_and_update_service_health
from usage_reports import fetch_and_update_usage_reports
from workload_activity import upload_daily_snapshot, send_health_digest_email

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("m365_collector")


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes")


# ── Config ─────────────────────────────────────────────────────────────────────
SIGNIN_INTERVAL_SECONDS = int(os.environ.get("SIGNIN_INTERVAL_SECONDS", 300))       # 5 min
LICENSE_INTERVAL_SECONDS = int(os.environ.get("LICENSE_INTERVAL_SECONDS", 3600))    # 1 hour
SIGNIN_LOOKBACK_MINUTES = int(os.environ.get("SIGNIN_LOOKBACK_MINUTES", 10))        # overlap window
FETCH_NON_INTERACTIVE = _env_bool("FETCH_NON_INTERACTIVE", True)
PROMETHEUS_PORT = int(os.environ.get("PROMETHEUS_PORT", 8000))

ENABLE_DIRECTORY_METRICS = _env_bool("ENABLE_DIRECTORY_METRICS", True)
DIRECTORY_INTERVAL_SECONDS = int(os.environ.get("DIRECTORY_INTERVAL_SECONDS", 3600))

ENABLE_SERVICE_HEALTH = _env_bool("ENABLE_SERVICE_HEALTH", True)
SERVICE_HEALTH_INTERVAL_SECONDS = int(os.environ.get("SERVICE_HEALTH_INTERVAL_SECONDS", 600))

ENABLE_USAGE_REPORTS = _env_bool("ENABLE_USAGE_REPORTS", True)
USAGE_REPORTS_INTERVAL_SECONDS = int(os.environ.get("USAGE_REPORTS_INTERVAL_SECONDS", 21600))

SNAPSHOT_SITE_ID = os.environ.get("SNAPSHOT_SITE_ID", "").strip()
SNAPSHOT_USER_UPN = os.environ.get("SNAPSHOT_USER_UPN", "").strip()
SNAPSHOT_FOLDER = os.environ.get("SNAPSHOT_FOLDER", "m365-monitoring-snapshots").strip()
SNAPSHOT_INTERVAL_SECONDS = int(os.environ.get("SNAPSHOT_INTERVAL_SECONDS", 86400))

MAIL_DIGEST_FROM = os.environ.get("MAIL_DIGEST_FROM", "").strip()
MAIL_DIGEST_TO = os.environ.get("MAIL_DIGEST_TO", "").strip()
MAIL_DIGEST_INTERVAL_SECONDS = int(os.environ.get("MAIL_DIGEST_INTERVAL_SECONDS", 86400))

# ── Collector health metrics ────────────────────────────────────────────────────
collect_errors = Counter(
    "m365_collector_errors_total",
    "Total collection errors",
    ["collector"],
)
last_collect_timestamp = Gauge(
    "m365_collector_last_success_timestamp",
    "Unix timestamp of last successful collection",
    ["collector"],
)
collector_up = Gauge(
    "m365_collector_up",
    "Whether the last collection run succeeded (1=up, 0=down)",
    ["collector"],
)

_stop_event = threading.Event()


def _run_loop(
    job_name: str,
    interval_seconds: int,
    fn: Callable[[str], None],
    initial_delay: int = 0,
) -> None:
    logger.info("Starting %s loop (every %ds)", job_name, interval_seconds)
    if initial_delay > 0 and _stop_event.wait(initial_delay):
        return

    while not _stop_event.is_set():
        try:
            token = get_access_token()
            fn(token)
            last_collect_timestamp.labels(collector=job_name).set(time.time())
            collector_up.labels(collector=job_name).set(1)
        except Exception as e:
            logger.error("%s error: %s", job_name, e)
            collect_errors.labels(collector=job_name).inc()
            collector_up.labels(collector=job_name).set(0)
        _stop_event.wait(interval_seconds)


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

    jobs: list[tuple[str, int, Callable[[str], None], int]] = [
        (
            "signin",
            SIGNIN_INTERVAL_SECONDS,
            lambda tok: fetch_and_update_signin_metrics(
                tok,
                lookback_minutes=SIGNIN_LOOKBACK_MINUTES,
                fetch_non_interactive=FETCH_NON_INTERACTIVE,
            ),
            0,
        ),
        ("license", LICENSE_INTERVAL_SECONDS, fetch_and_update_license_metrics, 0),
    ]

    if ENABLE_DIRECTORY_METRICS:
        jobs.append(("directory", DIRECTORY_INTERVAL_SECONDS, fetch_and_update_directory_metrics, 0))
    if ENABLE_SERVICE_HEALTH:
        jobs.append(("service_health", SERVICE_HEALTH_INTERVAL_SECONDS, fetch_and_update_service_health, 0))
    if ENABLE_USAGE_REPORTS:
        jobs.append(("usage_reports", USAGE_REPORTS_INTERVAL_SECONDS, fetch_and_update_usage_reports, 0))

    if SNAPSHOT_SITE_ID or SNAPSHOT_USER_UPN:
        jobs.append((
            "snapshot",
            SNAPSHOT_INTERVAL_SECONDS,
            lambda tok: upload_daily_snapshot(
                tok,
                site_id=SNAPSHOT_SITE_ID,
                user_upn=SNAPSHOT_USER_UPN,
                folder=SNAPSHOT_FOLDER,
            ),
            30,
        ))

    if MAIL_DIGEST_FROM:
        recipients_raw = MAIL_DIGEST_TO or MAIL_DIGEST_FROM
        recipients = [r.strip() for r in recipients_raw.split(",") if r.strip()]
        if recipients:
            jobs.append((
                "mail_digest",
                MAIL_DIGEST_INTERVAL_SECONDS,
                lambda tok: send_health_digest_email(
                    tok,
                    sender_upn=MAIL_DIGEST_FROM,
                    recipients=recipients,
                ),
                45,
            ))

    for job_name, interval, fn, delay in jobs:
        thread = threading.Thread(
            target=_run_loop,
            args=(job_name, interval, fn, delay),
            daemon=True,
            name=job_name,
        )
        thread.start()

    logger.info(
        "Collector running (%d jobs: %s). Prometheus scrape endpoint: :%d/metrics",
        len(jobs),
        ", ".join(name for name, _, _, _ in jobs),
        PROMETHEUS_PORT,
    )

    while not _stop_event.is_set():
        _stop_event.wait(1)

    logger.info("Collector stopped cleanly")


if __name__ == "__main__":
    main()

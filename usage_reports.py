import csv
import io
import logging
import requests
from prometheus_client import Gauge

from auth import get_http_session
import collector_state

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"

SERVICE_COLUMNS = (
    "Office 365",
    "Exchange",
    "OneDrive",
    "SharePoint",
    "Teams",
    "Yammer",
    "Skype For Business",
)

active_users_daily = Gauge(
    "m365_active_users_daily",
    "Daily active users by Microsoft 365 workload from the latest 7-day usage report",
    ["service"],
)


def fetch_and_update_usage_reports(token: str) -> None:
    """
    Fetch Microsoft 365 7-day active user counts CSV and export the latest day's counts.
    Requires: Reports.Read.All
    """
    url = f"{GRAPH_BASE}/reports/getOffice365ActiveUserCounts(period='D7')"
    headers = {"Authorization": f"Bearer {token}"}
    session = get_http_session()

    try:
        resp = session.get(url, headers=headers, timeout=30)
        resp.raise_for_status()
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 403:
            logger.error(
                "Usage reports fetch failed (HTTP 403 Forbidden) — grant Graph application permission 'Reports.Read.All' with admin consent"
            )
        else:
            logger.error("Graph API usage reports fetch failed: %s", e)
        raise
    except requests.RequestException as e:
        logger.error("Graph API usage reports fetch failed: %s", e)
        raise

    csv_text = resp.content.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(csv_text))
    rows = [row for row in reader if (row.get("Report Date") or "").strip()]

    if not rows:
        logger.warning("Usage report CSV returned no dated rows")
        return

    latest_row = max(rows, key=lambda r: r["Report Date"].strip())
    report_date = latest_row["Report Date"].strip()

    counts: dict[str, int] = {}
    for col in SERVICE_COLUMNS:
        raw_val = (latest_row.get(col) or "").strip()
        if not raw_val:
            continue
        try:
            counts[col] = int(raw_val)
        except ValueError:
            logger.debug("Skipping non-integer usage column %s=%r", col, raw_val)

    active_users_daily.clear()
    for service, count in counts.items():
        active_users_daily.labels(service=service).set(count)

    collector_state.update_section(
        "usage_reports",
        {
            "report_date": report_date,
            "active_users": counts,
        },
    )

    logger.info("Usage reports synced (report date %s): %s", report_date, counts)

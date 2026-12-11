import logging
from collections import Counter
import requests
from prometheus_client import Gauge

from auth import get_http_session
import collector_state

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"

service_health_healthy = Gauge(
    "m365_service_health_healthy",
    "Whether a Microsoft 365 service is serviceOperational (1=healthy, 0=degraded/incident)",
    ["service", "status"],
)
service_active_issues = Gauge(
    "m365_service_active_issues",
    "Count of unresolved Microsoft 365 service issues by service and classification",
    ["service", "classification"],
)


def _fetch_paginated(url: str, headers: dict, params: dict | None = None) -> list[dict]:
    """Fetch all pages from a Graph v1.0 serviceAnnouncement endpoint."""
    session = get_http_session()
    items: list[dict] = []
    next_url: str | None = url
    next_params: dict | None = params

    while next_url:
        resp = session.get(next_url, headers=headers, params=next_params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        items.extend(data.get("value", []))
        next_url = data.get("@odata.nextLink")
        next_params = None

    return items


def fetch_and_update_service_health(token: str) -> None:
    """
    Fetch M365 service health overviews and unresolved issues.
    Requires: ServiceHealth.Read.All
    """
    headers = {"Authorization": f"Bearer {token}"}

    try:
        overviews = _fetch_paginated(
            f"{GRAPH_BASE}/admin/serviceAnnouncement/healthOverviews",
            headers,
        )
        issues = _fetch_paginated(
            f"{GRAPH_BASE}/admin/serviceAnnouncement/issues",
            headers,
            {"$filter": "isResolved eq false"},
        )
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 403:
            logger.error(
                "Service health fetch failed (HTTP 403 Forbidden) — grant Graph application permission 'ServiceHealth.Read.All' with admin consent"
            )
        else:
            logger.error("Graph API service health fetch failed: %s", e)
        raise
    except requests.RequestException as e:
        logger.error("Graph API service health fetch failed: %s", e)
        raise

    service_health_healthy.clear()
    service_health_list: list[dict] = []
    unhealthy_services: list[dict] = []

    for svc in overviews:
        service_name = svc.get("service") or svc.get("id") or "unknown"
        status = svc.get("status") or "unknown"
        is_healthy = 1 if status == "serviceOperational" else 0
        service_health_healthy.labels(service=service_name, status=status).set(is_healthy)

        entry = {"service": service_name, "status": status, "healthy": bool(is_healthy)}
        service_health_list.append(entry)
        if not is_healthy:
            unhealthy_services.append(entry)

    issue_counts: Counter[tuple[str, str]] = Counter()
    active_issue_summaries: list[dict] = []
    for issue in issues:
        if issue.get("isResolved", False):
            continue
        svc_name = issue.get("service") or "unknown"
        classification = issue.get("classification") or "unknown"
        issue_counts[(svc_name, classification)] += 1
        active_issue_summaries.append({
            "id": issue.get("id") or "",
            "service": svc_name,
            "classification": classification,
            "title": issue.get("title") or "",
        })

    service_active_issues.clear()
    for (svc_name, classification), count in issue_counts.items():
        service_active_issues.labels(service=svc_name, classification=classification).set(count)

    collector_state.update_section(
        "service_health",
        {
            "services": service_health_list,
            "unhealthy_services": unhealthy_services,
            "active_issues": active_issue_summaries,
        },
    )

    logger.info(
        "Service health synced — %d services (%d unhealthy), %d active issues",
        len(service_health_list),
        len(unhealthy_services),
        len(active_issue_summaries),
    )

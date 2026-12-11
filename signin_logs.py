import logging
import time
from datetime import datetime, timezone, timedelta
import requests
from prometheus_client import Counter, Gauge

from auth import get_http_session
import collector_state

logger = logging.getLogger(__name__)

GRAPH_V1_BASE = "https://graph.microsoft.com/v1.0"
GRAPH_BETA_BASE = "https://graph.microsoft.com/beta"

# Fields we care about — reduces payload size
SELECT_FIELDS = ",".join([
    "id",
    "createdDateTime",
    "userPrincipalName",
    "ipAddress",
    "isInteractive",
    "appDisplayName",
    "clientAppUsed",
    "status",
    "location",
    "conditionalAccessStatus",
])

# Prometheus metrics for sign-in events
signin_events_total = Counter(
    "m365_signin_events_total",
    "Total sign-in events observed",
    ["type", "status", "conditional_access"],
)
signin_by_app_total = Counter(
    "m365_signin_by_app_total",
    "Total sign-in events grouped by application",
    ["app", "status", "type"],
)
signin_by_country_total = Counter(
    "m365_signin_by_country_total",
    "Total sign-in events grouped by country",
    ["country", "status"],
)
signin_error_codes_total = Counter(
    "m365_signin_error_codes_total",
    "Total failed sign-in events by error code and application",
    ["error_code", "app"],
)
signin_unique_users_window = Gauge(
    "m365_signin_unique_users_window",
    "Number of unique users seen in the current lookback window",
    ["type"],
)

# Deduplication map: event_id -> unix timestamp when first observed
_seen_ids: dict[str, float] = {}


def _fetch_paginated_signins(url: str, headers: dict, params: dict) -> list[dict]:
    """Fetch all pages from a Graph signIns endpoint."""
    session = get_http_session()
    entries: list[dict] = []
    next_url: str | None = url
    next_params: dict | None = params

    while next_url:
        resp = session.get(next_url, headers=headers, params=next_params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        page_entries = data.get("value", [])
        entries.extend(page_entries)
        next_url = data.get("@odata.nextLink")
        next_params = None  # nextLink already encodes query parameters

    return entries


def _prune_seen_ids(now: float, ttl_seconds: int) -> None:
    """Remove seen event IDs older than ttl_seconds to bound memory growth."""
    cutoff = now - ttl_seconds
    expired = [event_id for event_id, ts in _seen_ids.items() if ts < cutoff]
    for event_id in expired:
        del _seen_ids[event_id]


def fetch_and_update_signin_metrics(
    token: str,
    lookback_minutes: int = 10,
    fetch_non_interactive: bool = True,
) -> None:
    """
    Fetch sign-in logs (interactive from v1.0 and optionally non-interactive from beta)
    over the last `lookback_minutes` and update Prometheus metrics.

    Requires: AuditLog.Read.All (plus Entra ID P1/P2 for non-interactive sign-ins)
    """
    since = datetime.now(timezone.utc) - timedelta(minutes=lookback_minutes)
    since_str = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Interactive sign-ins (v1.0)
    v1_url = f"{GRAPH_V1_BASE}/auditLogs/signIns"
    v1_params = {
        "$filter": f"createdDateTime ge {since_str}",
        "$select": SELECT_FIELDS,
        "$top": 500,
        "$orderby": "createdDateTime desc",
    }
    try:
        interactive_entries = _fetch_paginated_signins(v1_url, headers, v1_params)
    except requests.RequestException as e:
        logger.error("Graph API interactive sign-in fetch failed: %s", e)
        raise

    tagged_entries: list[tuple[str, dict]] = [
        ("interactive" if entry.get("isInteractive", True) else "non_interactive", entry)
        for entry in interactive_entries
    ]

    # 2. Non-interactive sign-ins (beta) — graceful fallback if unavailable/unauthorized
    non_interactive_entries: list[dict] = []
    if fetch_non_interactive:
        beta_url = f"{GRAPH_BETA_BASE}/auditLogs/signIns"
        beta_params = {
            "$filter": (
                f"createdDateTime ge {since_str} "
                "and signInEventTypes/any(t: t eq 'nonInteractiveUser')"
            ),
            "$select": SELECT_FIELDS,
            "$top": 500,
            "$orderby": "createdDateTime desc",
        }
        try:
            non_interactive_entries = _fetch_paginated_signins(beta_url, headers, beta_params)
            for entry in non_interactive_entries:
                tagged_entries.append(("non_interactive", entry))
        except requests.RequestException as e:
            logger.warning(
                "Graph /beta non-interactive sign-in fetch failed (continuing with interactive only): %s",
                e,
            )

    now = time.time()
    _prune_seen_ids(now, max(lookback_minutes * 60 * 3, 3600))

    unique_users: dict[str, set[str]] = {"interactive": set(), "non_interactive": set()}
    new_events = 0

    for signin_type, entry in tagged_entries:
        upn = entry.get("userPrincipalName")
        if upn:
            unique_users[signin_type].add(upn)

        entry_id = entry.get("id") or ""
        if entry_id:
            if entry_id in _seen_ids:
                continue
            _seen_ids[entry_id] = now

        new_events += 1
        status_obj = entry.get("status") or {}
        error_code = status_obj.get("errorCode") or 0
        status_label = "success" if error_code == 0 else "failure"

        location_obj = entry.get("location") or {}
        country = location_obj.get("countryOrRegion") or "unknown"
        app = entry.get("appDisplayName") or "unknown"
        ca_status = entry.get("conditionalAccessStatus") or "unknown"

        signin_events_total.labels(
            type=signin_type,
            status=status_label,
            conditional_access=ca_status,
        ).inc()

        signin_by_app_total.labels(
            app=app,
            status=status_label,
            type=signin_type,
        ).inc()

        signin_by_country_total.labels(
            country=country,
            status=status_label,
        ).inc()

        if error_code != 0:
            signin_error_codes_total.labels(
                error_code=str(error_code),
                app=app,
            ).inc()

    signin_unique_users_window.labels(type="interactive").set(len(unique_users["interactive"]))
    signin_unique_users_window.labels(type="non_interactive").set(len(unique_users["non_interactive"]))

    collector_state.update_section(
        "signins",
        {
            "interactive_fetched": len(interactive_entries),
            "non_interactive_fetched": len(non_interactive_entries),
            "new_events": new_events,
            "unique_users_interactive": len(unique_users["interactive"]),
            "unique_users_non_interactive": len(unique_users["non_interactive"]),
        },
    )

    logger.info(
        "Sign-in sync — fetched: %d interactive, %d non-interactive | new: %d | unique users: %d/%d",
        len(interactive_entries),
        len(non_interactive_entries),
        new_events,
        len(unique_users["interactive"]),
        len(unique_users["non_interactive"]),
    )

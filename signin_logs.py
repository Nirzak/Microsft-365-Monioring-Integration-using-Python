import logging
from datetime import datetime, timezone, timedelta
import requests

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"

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


def fetch_signin_logs(token: str, lookback_minutes: int = 60) -> list[dict]:
    """
    Fetch sign-in logs (both interactive and non-interactive) from the
    last `lookback_minutes` minutes.

    Requires: AuditLog.Read.All
    Non-interactive logs live at /auditLogs/signIns with isInteractive=false.
    Both types are returned from the same endpoint — isInteractive is a field.
    """
    since = datetime.now(timezone.utc) - timedelta(minutes=lookback_minutes)
    since_str = since.strftime("%Y-%m-%dT%H:%M:%SZ")

    url = f"{GRAPH_BASE}/auditLogs/signIns"
    params = {
        "$filter": f"createdDateTime ge {since_str}",
        "$select": SELECT_FIELDS,
        "$top": 500,
        "$orderby": "createdDateTime desc",
    }
    headers = {"Authorization": f"Bearer {token}"}

    all_entries = []

    while url:
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=30)
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.error("Graph API sign-in fetch failed: %s", e)
            raise

        data = resp.json()
        entries = data.get("value", [])
        all_entries.extend(entries)

        logger.info("Fetched %d sign-in entries (total so far: %d)", len(entries), len(all_entries))

        # Follow OData nextLink for pagination
        url = data.get("@odata.nextLink")
        params = {}  # nextLink already contains all params

    interactive = sum(1 for e in all_entries if e.get("isInteractive", True))
    non_interactive = len(all_entries) - interactive
    logger.info(
        "Sign-in totals — interactive: %d, non-interactive: %d",
        interactive,
        non_interactive,
    )

    return all_entries

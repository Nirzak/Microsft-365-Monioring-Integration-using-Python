import os
import time
import json
import logging
import requests

logger = logging.getLogger(__name__)

LOKI_URL = os.environ.get("LOKI_URL", "http://localhost:3100")
LOKI_PUSH_ENDPOINT = f"{LOKI_URL}/loki/api/v1/push"


def _ns_timestamp(iso_str: str) -> str:
    """Convert ISO8601 string to nanosecond unix timestamp string for Loki."""
    from datetime import datetime, timezone

    # Graph API returns e.g. "2024-04-18T10:23:45Z" or with ms
    iso_str = iso_str.replace("Z", "+00:00")
    dt = datetime.fromisoformat(iso_str)
    dt = dt.astimezone(timezone.utc)
    ns = int(dt.timestamp() * 1e9)
    return str(ns)


def push_signin_logs(entries: list[dict]) -> None:
    """
    Push sign-in log entries to Loki.
    Each entry is a dict from the Graph API signIns response.
    Entries are grouped into two streams: interactive and non-interactive.
    """
    if not entries:
        return

    streams: dict[str, list] = {"interactive": [], "non_interactive": []}

    for entry in entries:
        is_interactive = entry.get("isInteractive", True)
        stream_key = "interactive" if is_interactive else "non_interactive"

        ts = _ns_timestamp(entry.get("createdDateTime", ""))

        log_line = json.dumps({
            "user": entry.get("userPrincipalName", "unknown"),
            "ip": entry.get("ipAddress", ""),
            "app": entry.get("appDisplayName", ""),
            "status": entry.get("status", {}).get("errorCode", 0),
            "location": entry.get("location", {}).get("city", ""),
            "country": entry.get("location", {}).get("countryOrRegion", ""),
            "client_app": entry.get("clientAppUsed", ""),
            "conditional_access": entry.get("conditionalAccessStatus", ""),
            "id": entry.get("id", ""),
        })

        streams[stream_key].append([ts, log_line])

    loki_streams = []
    for stream_type, values in streams.items():
        if values:
            loki_streams.append({
                "stream": {
                    "job": "m365_signin",
                    "type": stream_type,
                    "tenant": os.environ.get("AZURE_TENANT_ID", "unknown"),
                },
                "values": values,
            })

    if not loki_streams:
        return

    payload = {"streams": loki_streams}

    try:
        resp = requests.post(
            LOKI_PUSH_ENDPOINT,
            json=payload,
            timeout=10,
            headers={"Content-Type": "application/json"},
        )
        resp.raise_for_status()
        logger.info("Pushed %d sign-in entries to Loki", len(entries))
    except requests.RequestException as e:
        logger.error("Failed to push to Loki: %s", e)
        raise

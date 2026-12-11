import logging
from collections import Counter
from datetime import datetime, timezone
import requests
from prometheus_client import Gauge

from auth import get_http_session
import collector_state

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"

# Prometheus gauges
users_total = Gauge(
    "m365_users_total",
    "Total Entra ID users grouped by type, enabled state, and license status",
    ["user_type", "account_enabled", "licensed"],
)
groups_total = Gauge(
    "m365_groups_total",
    "Total Entra ID groups grouped by type and Teams enablement",
    ["group_type", "teams_enabled"],
)
app_registrations_total = Gauge(
    "m365_app_registrations_total",
    "Total Entra ID app registrations",
)
app_credential_days_remaining = Gauge(
    "m365_app_credential_days_remaining",
    "Days remaining until app secret or certificate expires",
    ["app_name", "app_id", "cred_type", "cred_name"],
)
app_credentials_expiring_soon = Gauge(
    "m365_app_credentials_expiring_soon",
    "Count of app credentials by expiry window (expired, 30d, 90d)",
    ["window"],
)


def _fetch_paginated(url: str, headers: dict, params: dict | None = None) -> list[dict]:
    """Fetch all pages from a Graph v1.0 collection endpoint."""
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


def _parse_iso_utc(iso_str: str) -> datetime:
    """Parse an ISO 8601 timestamp string into an aware UTC datetime."""
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _fetch_users(token: str) -> dict:
    """Fetch directory users and update m365_users_total. Requires User.Read.All."""
    headers = {"Authorization": f"Bearer {token}"}
    users = _fetch_paginated(
        f"{GRAPH_BASE}/users",
        headers,
        {"$select": "id,accountEnabled,userType,assignedLicenses", "$top": 999},
    )

    counts: Counter[tuple[str, str, str]] = Counter()
    for user in users:
        user_type = (user.get("userType") or "unknown").lower()
        account_enabled = "true" if user.get("accountEnabled", False) else "false"
        licensed = "true" if user.get("assignedLicenses") else "false"
        counts[(user_type, account_enabled, licensed)] += 1

    users_total.clear()
    for (user_type, account_enabled, licensed), count in counts.items():
        users_total.labels(
            user_type=user_type,
            account_enabled=account_enabled,
            licensed=licensed,
        ).set(count)

    logger.info("Directory users synced: %d total", len(users))
    return {
        "total": len(users),
        "enabled": sum(c for (_, en, _), c in counts.items() if en == "true"),
        "guests": sum(c for (ut, _, _), c in counts.items() if ut == "guest"),
        "licensed": sum(c for (_, _, lic), c in counts.items() if lic == "true"),
    }


def _fetch_groups(token: str) -> dict:
    """Fetch directory groups and update m365_groups_total. Requires Group.Read.All."""
    headers = {"Authorization": f"Bearer {token}"}
    groups = _fetch_paginated(
        f"{GRAPH_BASE}/groups",
        headers,
        {
            "$select": "id,groupTypes,securityEnabled,mailEnabled,resourceProvisioningOptions",
            "$top": 999,
        },
    )

    counts: Counter[tuple[str, str]] = Counter()
    for group in groups:
        group_types = group.get("groupTypes") or []
        security_enabled = bool(group.get("securityEnabled"))
        mail_enabled = bool(group.get("mailEnabled"))
        provisioning = group.get("resourceProvisioningOptions") or []

        if "Unified" in group_types:
            group_type = "m365"
        elif security_enabled and mail_enabled:
            group_type = "mail_enabled_security"
        elif security_enabled:
            group_type = "security"
        else:
            group_type = "distribution"

        teams_enabled = "true" if "Team" in provisioning else "false"
        counts[(group_type, teams_enabled)] += 1

    groups_total.clear()
    for (group_type, teams_enabled), count in counts.items():
        groups_total.labels(group_type=group_type, teams_enabled=teams_enabled).set(count)

    logger.info("Directory groups synced: %d total", len(groups))
    return {
        "total": len(groups),
        "m365": sum(c for (gt, _), c in counts.items() if gt == "m365"),
        "teams": sum(c for (_, tm), c in counts.items() if tm == "true"),
    }


def _fetch_applications(token: str) -> dict:
    """Fetch app registrations and credential expiry. Requires Application.Read.All."""
    headers = {"Authorization": f"Bearer {token}"}
    apps = _fetch_paginated(
        f"{GRAPH_BASE}/applications",
        headers,
        {
            "$select": "id,displayName,appId,passwordCredentials,keyCredentials",
            "$top": 999,
        },
    )

    now = datetime.now(timezone.utc)
    seen_labels: set[tuple[str, str, str]] = set()
    cred_rows: list[tuple[str, str, str, str, float]] = []
    expiring_30d: list[dict] = []
    window_counts = {"expired": 0, "30d": 0, "90d": 0}

    for app in apps:
        app_name = app.get("displayName") or "unnamed"
        app_id = app.get("appId") or app.get("id") or ""

        cred_groups = (
            ("secret", app.get("passwordCredentials") or []),
            ("certificate", app.get("keyCredentials") or []),
        )
        for cred_type, creds in cred_groups:
            for cred in creds:
                end_str = cred.get("endDateTime")
                if not end_str:
                    continue
                end_dt = _parse_iso_utc(end_str)
                days_remaining = round((end_dt - now).total_seconds() / 86400, 1)

                key_id = cred.get("keyId") or ""
                cred_name = cred.get("displayName") or key_id or "unnamed"
                label_key = (app_id, cred_type, cred_name)
                if label_key in seen_labels:
                    suffix = key_id[:8] if key_id else str(len(seen_labels))
                    cred_name = f"{cred_name} ({suffix})"
                    label_key = (app_id, cred_type, cred_name)
                seen_labels.add(label_key)

                cred_rows.append((app_name, app_id, cred_type, cred_name, days_remaining))

                if days_remaining <= 0:
                    window_counts["expired"] += 1
                    expiring_30d.append({
                        "app_name": app_name,
                        "app_id": app_id,
                        "cred_type": cred_type,
                        "cred_name": cred_name,
                        "days_remaining": days_remaining,
                    })
                else:
                    if days_remaining <= 30:
                        window_counts["30d"] += 1
                        expiring_30d.append({
                            "app_name": app_name,
                            "app_id": app_id,
                            "cred_type": cred_type,
                            "cred_name": cred_name,
                            "days_remaining": days_remaining,
                        })
                    if days_remaining <= 90:
                        window_counts["90d"] += 1

    app_registrations_total.set(len(apps))
    app_credential_days_remaining.clear()
    for app_name, app_id, cred_type, cred_name, days_remaining in cred_rows:
        app_credential_days_remaining.labels(
            app_name=app_name,
            app_id=app_id,
            cred_type=cred_type,
            cred_name=cred_name,
        ).set(days_remaining)

    for window, count in window_counts.items():
        app_credentials_expiring_soon.labels(window=window).set(count)

    expiring_30d.sort(key=lambda item: item["days_remaining"])
    logger.info(
        "App registrations synced: %d apps, %d credentials (expired=%d, <=30d=%d, <=90d=%d)",
        len(apps),
        len(cred_rows),
        window_counts["expired"],
        window_counts["30d"],
        window_counts["90d"],
    )
    return {
        "total": len(apps),
        "credentials_total": len(cred_rows),
        "window_counts": window_counts,
        "expiring_credentials": expiring_30d,
    }


def fetch_and_update_directory_metrics(token: str) -> None:
    """
    Fetch Entra ID users, groups, and app credential expiry metrics.
    Sub-collectors degrade gracefully on HTTP 403 while logging the missing permission.
    """
    sub_collectors = (
        ("users", "User.Read.All", _fetch_users),
        ("groups", "Group.Read.All", _fetch_groups),
        ("applications", "Application.Read.All", _fetch_applications),
    )

    summary: dict[str, dict] = {}
    errors: list[Exception] = []
    forbidden_count = 0

    for name, permission, fn in sub_collectors:
        try:
            summary[name] = fn(token)
        except requests.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else None
            if status_code == 403:
                forbidden_count += 1
                logger.warning(
                    "Skipping %s metrics (HTTP 403 Forbidden) — grant Graph application permission '%s' with admin consent",
                    name,
                    permission,
                )
            else:
                logger.error("Directory %s fetch failed: %s", name, e)
                errors.append(e)
        except requests.RequestException as e:
            logger.error("Directory %s fetch failed: %s", name, e)
            errors.append(e)

    if summary:
        collector_state.update_section("directory", summary)

    if errors:
        raise errors[0]
    if forbidden_count == len(sub_collectors):
        raise RuntimeError(
            "All directory sub-collectors returned HTTP 403; grant User.Read.All, Group.Read.All, or Application.Read.All"
        )

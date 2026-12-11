import html
import json
import logging
import time
from datetime import datetime, timezone
from urllib.parse import quote
import requests
from prometheus_client import Counter, Gauge

from auth import get_http_session
import collector_state

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"

snapshot_uploads_total = Counter(
    "m365_snapshot_uploads_total",
    "Total daily monitoring snapshot uploads to SharePoint or OneDrive",
    ["target", "status"],
)
snapshot_last_success_timestamp = Gauge(
    "m365_snapshot_last_success_timestamp",
    "Unix timestamp of the last successful monitoring snapshot upload",
)
mail_digests_total = Counter(
    "m365_mail_digests_total",
    "Total tenant health digest emails sent via Microsoft Graph",
    ["status"],
)
mail_digest_last_success_timestamp = Gauge(
    "m365_mail_digest_last_success_timestamp",
    "Unix timestamp of the last successful health digest email",
)


def upload_daily_snapshot(
    token: str,
    site_id: str = "",
    user_upn: str = "",
    folder: str = "m365-monitoring-snapshots",
) -> None:
    """
    Upload the current collector state as a daily JSON snapshot to SharePoint or OneDrive.
    Requires: Files.ReadWrite.All (or Sites.Selected for SharePoint).
    """
    site_id = site_id.strip()
    user_upn = user_upn.strip()
    clean_folder = folder.strip().strip("/")
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    filename = f"snapshot-{date_str}.json"
    rel_path = f"{clean_folder}/{filename}" if clean_folder else filename
    encoded_path = "/".join(quote(part, safe="") for part in rel_path.split("/"))

    if site_id:
        target = "sharepoint"
        url = f"{GRAPH_BASE}/sites/{quote(site_id, safe='')}/drive/root:/{encoded_path}:/content"
    elif user_upn:
        target = "onedrive"
        url = f"{GRAPH_BASE}/users/{quote(user_upn, safe='')}/drive/root:/{encoded_path}:/content"
    else:
        raise ValueError("Either site_id or user_upn must be configured for snapshot upload")

    snapshot = collector_state.get_snapshot()
    payload = json.dumps(snapshot, indent=2, sort_keys=True).encode("utf-8")

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    session = get_http_session()

    try:
        resp = session.put(url, headers=headers, data=payload, timeout=30)
        resp.raise_for_status()
    except requests.HTTPError as e:
        snapshot_uploads_total.labels(target=target, status="failure").inc()
        if e.response is not None and e.response.status_code == 403:
            logger.error(
                "Snapshot upload to %s failed (HTTP 403 Forbidden) — grant Graph application permission 'Files.ReadWrite.All' (or 'Sites.Selected') with admin consent",
                target,
            )
        else:
            logger.error("Snapshot upload to %s failed: %s", target, e)
        raise
    except requests.RequestException as e:
        snapshot_uploads_total.labels(target=target, status="failure").inc()
        logger.error("Snapshot upload to %s failed: %s", target, e)
        raise

    snapshot_uploads_total.labels(target=target, status="success").inc()
    snapshot_last_success_timestamp.set(time.time())
    logger.info("Uploaded daily monitoring snapshot to %s (%s)", target, rel_path)


def _render_digest_html(snapshot: dict) -> str:
    """Build an HTML-escaped tenant health summary email body from collector_state."""
    generated_at = html.escape(str(snapshot.get("generated_at", "")))
    licenses = (snapshot.get("licenses") or {}).get("skus", [])
    directory = snapshot.get("directory") or {}
    service_health = snapshot.get("service_health") or {}
    usage = snapshot.get("usage_reports") or {}
    signins = snapshot.get("signins") or {}

    parts: list[str] = [
        "<html><body style='font-family:Segoe UI,Arial,sans-serif;color:#1f2937;'>",
        "<h2>Microsoft 365 Tenant Health Digest</h2>",
        f"<p><strong>Generated (UTC):</strong> {generated_at}</p>",
    ]

    # Credentials expiring <= 30d
    expiring = ((directory.get("applications") or {}).get("expiring_credentials")) or []
    parts.append("<h3>App Secrets &amp; Certificates Expiring (&le; 30 days)</h3>")
    if expiring:
        parts.append("<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse;'>")
        parts.append("<tr><th>App</th><th>Type</th><th>Credential</th><th>Days Remaining</th></tr>")
        for cred in expiring:
            parts.append(
                "<tr>"
                f"<td>{html.escape(str(cred.get('app_name', '')))}</td>"
                f"<td>{html.escape(str(cred.get('cred_type', '')))}</td>"
                f"<td>{html.escape(str(cred.get('cred_name', '')))}</td>"
                f"<td>{html.escape(str(cred.get('days_remaining', '')))}</td>"
                "</tr>"
            )
        parts.append("</table>")
    else:
        parts.append("<p>No app secrets or certificates expiring within 30 days.</p>")

    # Service health
    unhealthy = service_health.get("unhealthy_services") or []
    issues = service_health.get("active_issues") or []
    parts.append("<h3>Service Health</h3>")
    if unhealthy or issues:
        if unhealthy:
            parts.append("<ul>")
            for svc in unhealthy:
                parts.append(
                    f"<li><strong>{html.escape(str(svc.get('service', '')))}</strong>: "
                    f"{html.escape(str(svc.get('status', '')))}</li>"
                )
            parts.append("</ul>")
        if issues:
            parts.append(f"<p>Active unresolved issues: {len(issues)}</p><ul>")
            for issue in issues[:10]:
                parts.append(
                    f"<li>[{html.escape(str(issue.get('service', '')))}] "
                    f"{html.escape(str(issue.get('classification', '')))}: "
                    f"{html.escape(str(issue.get('title', '')))}</li>"
                )
            parts.append("</ul>")
    else:
        parts.append("<p>All monitored Microsoft 365 services are operational.</p>")

    # Licenses
    parts.append("<h3>Licenses</h3>")
    if licenses:
        parts.append("<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse;'>")
        parts.append("<tr><th>SKU</th><th>Consumed</th><th>Prepaid</th><th>Available</th><th>Utilization</th></tr>")
        for sku in licenses:
            parts.append(
                "<tr>"
                f"<td>{html.escape(str(sku.get('sku', '')))}</td>"
                f"<td>{html.escape(str(sku.get('consumed', 0)))}</td>"
                f"<td>{html.escape(str(sku.get('prepaid', 0)))}</td>"
                f"<td>{html.escape(str(sku.get('available', 0)))}</td>"
                f"<td>{html.escape(str(sku.get('utilization_percent', 0)))}%</td>"
                "</tr>"
            )
        parts.append("</table>")
    else:
        parts.append("<p>No license data collected yet.</p>")

    # Directory & Sign-ins
    users_info = directory.get("users") or {}
    groups_info = directory.get("groups") or {}
    apps_info = directory.get("applications") or {}
    parts.append("<h3>Directory &amp; Sign-In Summary</h3><ul>")
    if users_info:
        parts.append(
            f"<li>Users: {html.escape(str(users_info.get('total', 0)))} total "
            f"({html.escape(str(users_info.get('enabled', 0)))} enabled, "
            f"{html.escape(str(users_info.get('guests', 0)))} guests, "
            f"{html.escape(str(users_info.get('licensed', 0)))} licensed)</li>"
        )
    if groups_info:
        parts.append(
            f"<li>Groups: {html.escape(str(groups_info.get('total', 0)))} total "
            f"({html.escape(str(groups_info.get('m365', 0)))} M365, "
            f"{html.escape(str(groups_info.get('teams', 0)))} Teams)</li>"
        )
    if apps_info:
        parts.append(f"<li>App Registrations: {html.escape(str(apps_info.get('total', 0)))}</li>")
    if signins:
        parts.append(
            f"<li>Latest Sign-In Poll: {html.escape(str(signins.get('interactive_fetched', 0)))} interactive, "
            f"{html.escape(str(signins.get('non_interactive_fetched', 0)))} non-interactive</li>"
        )
    parts.append("</ul>")

    # Usage reports
    active_users = usage.get("active_users") or {}
    if active_users:
        report_date = html.escape(str(usage.get("report_date", "")))
        parts.append(f"<h3>Active Users by Workload (Report Date: {report_date})</h3><ul>")
        for svc_name, count in active_users.items():
            parts.append(
                f"<li>{html.escape(str(svc_name))}: {html.escape(str(count))}</li>"
            )
        parts.append("</ul>")

    parts.append("</body></html>")
    return "".join(parts)


def send_health_digest_email(token: str, sender_upn: str, recipients: list[str]) -> None:
    """
    Send an HTML tenant health digest email via Microsoft Graph sendMail.
    Requires: Mail.Send
    """
    sender_upn = sender_upn.strip()
    clean_recipients = [r.strip() for r in recipients if r.strip()]
    if not sender_upn or not clean_recipients:
        raise ValueError("sender_upn and at least one recipient are required for sendMail digest")

    snapshot = collector_state.get_snapshot()
    html_body = _render_digest_html(snapshot)
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    url = f"{GRAPH_BASE}/users/{quote(sender_upn, safe='')}/sendMail"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    body = {
        "message": {
            "subject": f"M365 Tenant Health Digest ({date_str})",
            "body": {
                "contentType": "HTML",
                "content": html_body,
            },
            "toRecipients": [
                {"emailAddress": {"address": addr}} for addr in clean_recipients
            ],
        },
        "saveToSentItems": False,
    }

    session = get_http_session()
    try:
        resp = session.post(url, headers=headers, json=body, timeout=30)
        resp.raise_for_status()
    except requests.HTTPError as e:
        mail_digests_total.labels(status="failure").inc()
        if e.response is not None and e.response.status_code == 403:
            logger.error(
                "Health digest sendMail failed (HTTP 403 Forbidden) — grant Graph application permission 'Mail.Send' with admin consent"
            )
        else:
            logger.error("Health digest sendMail failed: %s", e)
        raise
    except requests.RequestException as e:
        mail_digests_total.labels(status="failure").inc()
        logger.error("Health digest sendMail failed: %s", e)
        raise

    mail_digests_total.labels(status="success").inc()
    mail_digest_last_success_timestamp.set(time.time())
    logger.info("Sent M365 health digest email to %s", ", ".join(clean_recipients))

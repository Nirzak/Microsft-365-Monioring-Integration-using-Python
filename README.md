# Microsoft 365 Monitoring Collector (Prometheus + Grafana)

Lightweight Python collector that polls Microsoft Graph API across **licenses, Entra ID sign-ins, users/groups, app secret & certificate expiry, M365 service health, and usage reports**, with optional daily **SharePoint/OneDrive JSON snapshots** and **Exchange Online HTML health digests**. All metrics are exposed on `:8000/metrics` for your existing Prometheus and Grafana stack.

---

## 1. Entra ID App Registration Permissions

Create an App Registration in **Microsoft Entra ID** with a **Client Secret**, and grant the **Application permissions** (with Admin Consent) for the collectors you use:

| Permission | Scope | Purpose |
|---|---|---|
| `Organization.Read.All` | Required | Read subscribed SKUs (`GET /v1.0/subscribedSkus`) |
| `AuditLog.Read.All` | Required | Read interactive (`/v1.0/auditLogs/signIns`) and non-interactive (`/beta/auditLogs/signIns`) sign-in logs |
| `User.Read.All` | Optional read | Count users by type, enabled state, and license status (`ENABLE_DIRECTORY_METRICS=true`) |
| `Group.Read.All` | Optional read | Count M365, Security, Distribution, and Teams groups (`ENABLE_DIRECTORY_METRICS=true`) |
| `Application.Read.All` | Optional read | Monitor app secret & certificate days until expiration (`ENABLE_DIRECTORY_METRICS=true`) |
| `ServiceHealth.Read.All` | Optional read | Monitor M365 service health and unresolved incidents (`ENABLE_SERVICE_HEALTH=true`) |
| `Reports.Read.All` | Optional read | Fetch daily active user counts per workload (`ENABLE_USAGE_REPORTS=true`) |
| `Files.ReadWrite.All` *(or `Sites.Selected`)* | Opt-in write | Upload daily JSON snapshot to OneDrive or SharePoint (enabled when `SNAPSHOT_USER_UPN` or `SNAPSHOT_SITE_ID` is set) |
| `Mail.Send` | Opt-in write | Send HTML tenant health digest email (enabled when `MAIL_DIGEST_FROM` is set) |

Note down:
- `AZURE_TENANT_ID` (Directory ID)
- `AZURE_CLIENT_ID` (Application ID)
- `AZURE_CLIENT_SECRET` (Secret value)

> **Tip:** Non-interactive sign-in logs from `/beta/auditLogs/signIns` require an Entra ID P1/P2 license (included in M365 E5 Developer sandboxes). If `/beta` returns an error, the collector logs a warning and continues with interactive sign-ins. Individual directory sub-collectors also degrade gracefully on HTTP 403 if a permission hasn't been granted yet.

---

## 2. Configure & Run the Collector

Copy `.env.example` to `.env` and fill in your credentials:

```bash
cp .env.example .env
```

To enable the optional workload write jobs (great for automated M365 Developer activity + backups):
- **SharePoint snapshot:** set `SNAPSHOT_SITE_ID=<site-id>` (or **OneDrive snapshot:** set `SNAPSHOT_USER_UPN=admin@yourdomain.onmicrosoft.com`).
- **Health digest email:** set `MAIL_DIGEST_FROM=admin@yourdomain.onmicrosoft.com` and `MAIL_DIGEST_TO=you@example.com` (comma-separated for multiple recipients).

Start the collector with Docker Compose:

```bash
docker compose up -d --build
```

Verify metrics are exposed:

```bash
curl http://localhost:8000/metrics
```

---

## 3. Add Scrape Config to Your Existing Prometheus

Add the job from `prometheus.yml` to your existing Prometheus server configuration (replacing `<collector-host>` with your collector's hostname or IP), then reload Prometheus:

```yaml
scrape_configs:
  - job_name: m365_collector
    scrape_interval: 60s
    static_configs:
      - targets: ["<collector-host>:8000"]
```

---

## 4. Import (or Re-Import) the Prebuilt Grafana Dashboard

1. Open your Grafana UI → **Dashboards** → **New** → **Import**.
2. Click **Upload dashboard JSON file** and select `grafana/m365-monitoring-dashboard.json`.
3. Select your existing **Prometheus** datasource when prompted (if updating an earlier import, choose **Overwrite**), then click **Import**.

---

## 5. Exported Metrics Reference

| Metric | Type | Labels | Description |
|---|---|---|---|
| `m365_collector_up` | Gauge | `collector` | `1` if last collection succeeded, `0` otherwise |
| `m365_collector_errors_total` | Counter | `collector` | Total collection errors |
| `m365_collector_last_success_timestamp` | Gauge | `collector` | Unix timestamp of last successful run |
| `m365_license_consumed_units` | Gauge | `sku`, `sku_id` | Assigned/consumed license units |
| `m365_license_prepaid_units` | Gauge | `sku`, `sku_id` | Enabled prepaid license units |
| `m365_license_available_units` | Gauge | `sku`, `sku_id` | Remaining available license units |
| `m365_license_utilization_percent` | Gauge | `sku`, `sku_id` | Percentage of prepaid units consumed |
| `m365_signin_events_total` | Counter | `type`, `status`, `conditional_access` | Deduplicated sign-in events |
| `m365_signin_by_app_total` | Counter | `app`, `status`, `type` | Sign-in events by application |
| `m365_signin_by_country_total` | Counter | `country`, `status` | Sign-in events by country |
| `m365_signin_error_codes_total` | Counter | `error_code`, `app` | Failed sign-in events by Entra ID error code |
| `m365_signin_unique_users_window` | Gauge | `type` | Unique users observed in the lookback window |
| `m365_users_total` | Gauge | `user_type`, `account_enabled`, `licensed` | Directory users by type, enabled state, and license status |
| `m365_groups_total` | Gauge | `group_type`, `teams_enabled` | Directory groups by type and Teams enablement |
| `m365_app_registrations_total` | Gauge | — | Total Entra ID app registrations |
| `m365_app_credential_days_remaining` | Gauge | `app_name`, `app_id`, `cred_type`, `cred_name` | Days remaining until app secret or certificate expires |
| `m365_app_credentials_expiring_soon` | Gauge | `window` | Credential counts in `expired`, `30d`, and `90d` windows |
| `m365_service_health_healthy` | Gauge | `service`, `status` | `1` if `serviceOperational`, `0` otherwise |
| `m365_service_active_issues` | Gauge | `service`, `classification` | Unresolved M365 service issues |
| `m365_active_users_daily` | Gauge | `service` | Daily active users from the 7-day M365 activity report |
| `m365_snapshot_uploads_total` | Counter | `target`, `status` | Snapshot upload attempts (`sharepoint`/`onedrive`) |
| `m365_snapshot_last_success_timestamp` | Gauge | — | Unix timestamp of last successful snapshot upload |
| `m365_mail_digests_total` | Counter | `status` | Health digest emails sent via `sendMail` |
| `m365_mail_digest_last_success_timestamp` | Gauge | — | Unix timestamp of last successful digest email |

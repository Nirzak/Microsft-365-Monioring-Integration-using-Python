# Microsoft 365 Monitoring Collector (Prometheus + Grafana)

Lightweight Python collector that polls Microsoft Graph API for **Microsoft 365 license utilization** and **Entra ID sign-in activity**, and exposes all metrics on `:8000/metrics` for your existing Prometheus and Grafana stack.

---

## 1. Entra ID App Registration

Create an App Registration in **Microsoft Entra ID** and grant the following **Application permissions** (with Admin Consent):

| Permission | Purpose |
|---|---|
| `Organization.Read.All` | Read subscribed SKUs (`GET /v1.0/subscribedSkus`) |
| `AuditLog.Read.All` | Read interactive (`/v1.0/auditLogs/signIns`) and non-interactive (`/beta/auditLogs/signIns`) sign-in logs |

Create a **Client Secret** and note down:
- `AZURE_TENANT_ID` (Directory ID)
- `AZURE_CLIENT_ID` (Application ID)
- `AZURE_CLIENT_SECRET` (Secret value)

> **Note:** Non-interactive sign-in logs from `/beta/auditLogs/signIns` require an Entra ID P1/P2 license. If `/beta` returns an error on your tenant, the collector logs a warning and continues exporting interactive sign-ins without failing. You can also disable `/beta` polling by setting `FETCH_NON_INTERACTIVE=false`.

---

## 2. Configure & Run the Collector

Copy `.env.example` to `.env` and fill in your credentials:

```bash
cp .env.example .env
```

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

## 4. Import the Prebuilt Grafana Dashboard

1. Open your Grafana UI → **Dashboards** → **New** → **Import**.
2. Click **Upload dashboard JSON file** and select `grafana/m365-monitoring-dashboard.json`.
3. Select your existing **Prometheus** datasource when prompted, then click **Import**.

### Exported Metrics

| Metric | Type | Labels | Description |
|---|---|---|---|
| `m365_collector_up` | Gauge | `job` | `1` if last collection succeeded, `0` otherwise |
| `m365_collector_errors_total` | Counter | `job` | Total collection errors |
| `m365_collector_last_success_timestamp` | Gauge | `job` | Unix timestamp of last successful run |
| `m365_license_consumed_units` | Gauge | `sku`, `sku_id` | Assigned/consumed license units |
| `m365_license_prepaid_units` | Gauge | `sku`, `sku_id` | Enabled prepaid license units |
| `m365_license_available_units` | Gauge | `sku`, `sku_id` | Remaining available license units |
| `m365_license_utilization_percent` | Gauge | `sku`, `sku_id` | Percentage of prepaid units consumed |
| `m365_signin_events_total` | Counter | `type`, `status`, `conditional_access` | Deduplicated sign-in events |
| `m365_signin_by_app_total` | Counter | `app`, `status`, `type` | Sign-in events by application |
| `m365_signin_by_country_total` | Counter | `country`, `status` | Sign-in events by country |
| `m365_signin_error_codes_total` | Counter | `error_code`, `app` | Failed sign-in events by Entra ID error code |
| `m365_signin_unique_users_window` | Gauge | `type` | Unique users observed in the lookback window |

import logging
import requests
from prometheus_client import Gauge

from auth import get_http_session
import collector_state

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"

# Prometheus gauges
license_consumed = Gauge(
    "m365_license_consumed_units",
    "Number of consumed license units",
    ["sku", "sku_id"],
)
license_prepaid = Gauge(
    "m365_license_prepaid_units",
    "Number of prepaid (purchased) license units",
    ["sku", "sku_id"],
)
license_available = Gauge(
    "m365_license_available_units",
    "Number of available (unused) license units",
    ["sku", "sku_id"],
)
license_utilization_pct = Gauge(
    "m365_license_utilization_percent",
    "License utilization as a percentage (consumed/prepaid * 100)",
    ["sku", "sku_id"],
)


def fetch_and_update_license_metrics(token: str) -> None:
    """
    Fetch subscribed SKUs from Graph API (following pagination) and update Prometheus gauges.
    Requires: Organization.Read.All (or LicenseAssignment.ReadWrite.All)
    """
    url: str | None = f"{GRAPH_BASE}/subscribedSkus"
    headers = {"Authorization": f"Bearer {token}"}
    session = get_http_session()

    skus: list[dict] = []
    while url:
        try:
            resp = session.get(url, headers=headers, timeout=30)
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.error("Graph API license fetch failed: %s", e)
            raise

        data = resp.json()
        skus.extend(data.get("value", []))
        url = data.get("@odata.nextLink")

    logger.info("Fetched %d license SKUs", len(skus))

    # Clear stale SKU labels only after full fetch succeeds
    license_consumed.clear()
    license_prepaid.clear()
    license_available.clear()
    license_utilization_pct.clear()

    sku_summaries: list[dict] = []
    for sku in skus:
        sku_name = sku.get("skuPartNumber") or "UNKNOWN"
        sku_id = sku.get("skuId") or ""

        consumed = sku.get("consumedUnits") or 0
        prepaid_obj = sku.get("prepaidUnits") or {}
        prepaid = prepaid_obj.get("enabled") or 0
        available = max(prepaid - consumed, 0)
        utilization = round((consumed / prepaid * 100), 2) if prepaid > 0 else 0.0

        labels = {"sku": sku_name, "sku_id": sku_id}

        license_consumed.labels(**labels).set(consumed)
        license_prepaid.labels(**labels).set(prepaid)
        license_available.labels(**labels).set(available)
        license_utilization_pct.labels(**labels).set(utilization)

        sku_summaries.append({
            "sku": sku_name,
            "consumed": consumed,
            "prepaid": prepaid,
            "available": available,
            "utilization_percent": utilization,
        })

        logger.debug(
            "SKU %s — consumed: %d, prepaid: %d, utilization: %.1f%%",
            sku_name,
            consumed,
            prepaid,
            utilization,
        )

    collector_state.update_section("licenses", {"skus": sku_summaries})

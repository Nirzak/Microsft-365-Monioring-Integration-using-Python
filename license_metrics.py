import logging
import requests
from prometheus_client import Gauge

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
    Fetch subscribed SKUs from Graph API and update Prometheus gauges.
    Requires: Organization.Read.All (or LicenseAssignment.ReadWrite.All)
    """
    url = f"{GRAPH_BASE}/subscribedSkus"
    headers = {"Authorization": f"Bearer {token}"}

    try:
        resp = requests.get(url, headers=headers, timeout=30)
        resp.raise_for_status()
    except requests.RequestException as e:
        logger.error("Graph API license fetch failed: %s", e)
        raise

    skus = resp.json().get("value", [])
    logger.info("Fetched %d license SKUs", len(skus))

    for sku in skus:
        sku_name = sku.get("skuPartNumber", "UNKNOWN")
        sku_id = sku.get("skuId", "")

        consumed = sku.get("consumedUnits", 0)
        prepaid_obj = sku.get("prepaidUnits", {})
        prepaid = prepaid_obj.get("enabled", 0)
        available = max(prepaid - consumed, 0)
        utilization = round((consumed / prepaid * 100), 2) if prepaid > 0 else 0.0

        labels = {"sku": sku_name, "sku_id": sku_id}

        license_consumed.labels(**labels).set(consumed)
        license_prepaid.labels(**labels).set(prepaid)
        license_available.labels(**labels).set(available)
        license_utilization_pct.labels(**labels).set(utilization)

        logger.debug(
            "SKU %s — consumed: %d, prepaid: %d, utilization: %.1f%%",
            sku_name, consumed, prepaid, utilization,
        )

#!/usr/bin/env python3
"""
Azure NetApp Files IOPS-based autoscaler (production-grade)

Requirements:
- Python 3.9+
- Azure CLI logged in (`az login`)
- Permissions:
  * Microsoft.Insights/metrics/read
  * Microsoft.NetApp/netAppAccounts/capacityPools/volumes/read
  * Microsoft.NetApp/netAppAccounts/capacityPools/volumes/write
"""

import subprocess
import json
import datetime
import time
import sys
import logging
import statistics
from typing import List

# =========================
# CONFIGURATION
# =========================

SUBSCRIPTION_ID = "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"

RESOURCE_GROUP = "myResourceGroup"
ACCOUNT_NAME = "myNetAppAccount"
POOL_NAME = "myCapacityPool"
VOLUME_NAME = "myVolume"

# Metric & forecasting
METRIC_NAME = "VolumeIOPS"     # verify via az monitor metrics list-definitions
LOOKBACK_HOURS = 24
METRIC_INTERVAL = "PT1H"
SEASONAL_MULTIPLIER = 1.20

# Scaling thresholds
IOPS_SCALE_UP_THRESHOLD = 2000
SCALE_UP_GB = 200

# Guardrails
MIN_VOLUME_GB = 100
MAX_VOLUME_GB = 10240
VOLUME_INCREMENT_GB = 100
COOLDOWN_HOURS = 6

# Logging
LOG_LEVEL = logging.INFO

# =========================
# LOGGING
# =========================

logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s %(levelname)s %(message)s"
)

# =========================
# HELPERS
# =========================

def run_az(cmd: List[str]) -> dict:
    try:
        output = subprocess.check_output(cmd, stderr=subprocess.STDOUT)
        return json.loads(output)
    except subprocess.CalledProcessError as e:
        logging.error("Azure CLI error: %s", e.output.decode())
        sys.exit(1)


def get_resource_id() -> str:
    return (
        f"/subscriptions/{SUBSCRIPTION_ID}"
        f"/resourceGroups/{RESOURCE_GROUP}"
        f"/providers/Microsoft.NetApp"
        f"/netAppAccounts/{ACCOUNT_NAME}"
        f"/capacityPools/{POOL_NAME}"
        f"/volumes/{VOLUME_NAME}"
    )


# =========================
# METRICS
# =========================

def get_iops_metrics() -> List[float]:
    end_time = datetime.datetime.utcnow()
    start_time = end_time - datetime.timedelta(hours=LOOKBACK_HOURS)

    data = run_az([
        "az", "monitor", "metrics", "list",
        "--resource", get_resource_id(),
        "--metric", METRIC_NAME,
        "--interval", METRIC_INTERVAL,
        "--start-time", start_time.isoformat() + "Z",
        "--end-time", end_time.isoformat() + "Z",
        "--aggregation", "Average",
        "--output", "json"
    ])

    points = data["value"][0]["timeseries"][0]["data"]
    values = [p["average"] for p in points if p.get("average") is not None]

    logging.info("Collected %d IOPS datapoints", len(values))
    return values


# =========================
# FORECAST
# =========================

def forecast_iops(history: List[float]) -> float:
    if len(history) < 3:
        logging.warning("Insufficient data points for forecasting")
        return 0.0

    baseline = statistics.mean(history)
    predicted = baseline * SEASONAL_MULTIPLIER

    logging.info(
        "Baseline IOPS %.1f → Forecast %.1f",
        baseline, predicted
    )
    return predicted


# =========================
# VOLUME OPS
# =========================

def get_current_volume_size_gb() -> int:
    result = run_az([
        "az", "netappfiles", "volume", "show",
        "--resource-group", RESOURCE_GROUP,
        "--account-name", ACCOUNT_NAME,
        "--pool-name", POOL_NAME,
        "--name", VOLUME_NAME,
        "--query", "usageThreshold",
        "--output", "json"
    ])

    return int(result) // (1024 ** 3)


def get_last_resize_time() -> datetime.datetime | None:
    result = run_az([
        "az", "netappfiles", "volume", "show",
        "--resource-group", RESOURCE_GROUP,
        "--account-name", ACCOUNT_NAME,
        "--pool-name", POOL_NAME,
        "--name", VOLUME_NAME,
        "--query", "tags.lastResized",
        "--output", "json"
    ])

    if result:
        return datetime.datetime.fromisoformat(result)
    return None


def resize_volume(new_size_gb: int):
    now = datetime.datetime.utcnow().isoformat()

    run_az([
        "az", "netappfiles", "volume", "update",
        "--resource-group", RESOURCE_GROUP,
        "--account-name", ACCOUNT_NAME,
        "--pool-name", POOL_NAME,
        "--name", VOLUME_NAME,
        "--usage-threshold", str(new_size_gb * 1024 ** 3),
        "--set", f"tags.lastResized={now}"
    ])

    logging.info("Volume resized to %d GB", new_size_gb)


# =========================
# GUARDRAILS
# =========================

def apply_size_constraints(size_gb: int) -> int:
    size_gb = max(size_gb, MIN_VOLUME_GB)
    size_gb = min(size_gb, MAX_VOLUME_GB)

    if size_gb % VOLUME_INCREMENT_GB != 0:
        size_gb = (
            (size_gb // VOLUME_INCREMENT_GB) + 1
        ) * VOLUME_INCREMENT_GB

    return size_gb


def cooldown_expired(last_resize: datetime.datetime | None) -> bool:
    if not last_resize:
        return True

    delta = datetime.datetime.utcnow() - last_resize
    return delta >= datetime.timedelta(hours=COOLDOWN_HOURS)


# =========================
# MAIN
# =========================

def main():
    logging.info("Starting ANF IOPS autoscaler")

    history = get_iops_metrics()
    if not history:
        logging.warning("No IOPS data available, exiting")
        return

    predicted_iops = forecast_iops(history)

    if predicted_iops <= IOPS_SCALE_UP_THRESHOLD:
        logging.info("No scaling required")
        return

    last_resize = get_last_resize_time()
    if not cooldown_expired(last_resize):
        logging.info("Cooldown active, skipping resize")
        return

    current_size = get_current_volume_size_gb()
    target_size = apply_size_constraints(
        current_size + SCALE_UP_GB
    )

    if target_size == current_size:
        logging.info("Already at constrained maximum size")
        return

    logging.info(
        "Scaling volume from %d GB → %d GB",
        current_size, target_size
    )

    resize_volume(target_size)


if __name__ == "__main__":
    main()

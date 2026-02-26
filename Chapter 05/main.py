from googleapiclient import discovery
from google.auth import default
import logging
import os

logging.basicConfig(level=logging.INFO)

PROJECT_ID = os.environ["PROJECT_ID"]
ZONE = os.environ["ZONE"]
INSTANCES = os.environ["INSTANCES"].split(",")

def stop_vms(request):
    """
    Stops a list of Compute Engine VMs.
    Safe to call multiple times (idempotent).
    """

    credentials, _ = default()
    compute = discovery.build(
        "compute", "v1", credentials=credentials, cache_discovery=False
    )

    stopped = []
    skipped = []

    for instance in INSTANCES:
        instance = instance.strip()

        try:
            vm = compute.instances().get(
                project=PROJECT_ID,
                zone=ZONE,
                instance=instance
            ).execute()

            status = vm["status"]

            if status == "TERMINATED":
                skipped.append(instance)
                continue

            compute.instances().stop(
                project=PROJECT_ID,
                zone=ZONE,
                instance=instance
            ).execute()

            stopped.append(instance)

        except Exception as e:
            logging.error("Error stopping %s: %s", instance, e)

    return {
        "stopped": stopped,
        "skipped": skipped,
    }

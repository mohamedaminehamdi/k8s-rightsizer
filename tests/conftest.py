"""A fake Prometheus (via respx) serving canned results for a small `shop` namespace.

Workloads in the fixture:
  shop/deploy/web  2 pods via ReplicaSet web-7d9c4, containers `app` (over-provisioned)
                   and `proxy` (no requests set, tiny usage -> floors)
  shop/sts/db      1 pod, under-provisioned (recommendation costs more)
  shop/pod/debug   bare pod, only 2h of data -> skipped
  shop/deploy/old  no running pods -> skipped
"""

from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest
import respx

from k8s_rightsizer.collect import ContainerUsage
from k8s_rightsizer.prometheus import Prometheus

PROM_URL = "http://prometheus.example.com"
NOW = 1_735_000_000.0
HOUR, DAY = 3600, 86400
MiB, GiB = 1024**2, 1024**3

# Substring of the PromQL -> result key; first match wins (order matters).
QUERY_KEYS = [
    ("quantile_over_time", "cpu_p95"),
    ("min_over_time(timestamp", "first_seen"),
    ("max_over_time(container_memory_working_set_bytes", "memory_max"),
    ("container_memory_working_set_bytes", "live"),
    ("kube_pod_container_resource_requests", "requests"),
    ("kube_pod_container_resource_limits", "limits"),
    ("kube_pod_owner", "pod_owners"),
    ("kube_replicaset_owner", "replicaset_owners"),
    ("kube_pod_labels", "pod_labels"),
]


def vector(samples) -> dict:
    result = [{"metric": labels, "value": [NOW, str(value)]} for labels, value in samples]
    return {"status": "success", "data": {"resultType": "vector", "result": result}}



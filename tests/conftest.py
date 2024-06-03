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


def usage(container="app", workload="web", replicas=1, kind="Deployment", **kw):
    """A ContainerUsage with sensible defaults (7 days of data, 100m / 200Mi peak)."""
    defaults = {"cpu_p95": 0.1, "memory_max": 200 * MiB, "first_seen": NOW - 7 * DAY}
    u = ContainerUsage("shop", kind, workload, container, **{**defaults, **kw})
    u.live_pods.update(f"{workload}-{i}" for i in range(replicas))
    return u


def make_cluster() -> dict[str, list]:
    web1 = {"namespace": "shop", "pod": "web-7d9c4-abcde"}
    web2 = {"namespace": "shop", "pod": "web-7d9c4-fghij"}
    db = {"namespace": "shop", "pod": "db-0"}
    debug = {"namespace": "shop", "pod": "debug"}
    old = {"namespace": "shop", "pod": "old-5f6b7-zzzzz"}

    # pod, container, cpu p95 (cores), memory max (bytes), first seen, memory now (None = gone)
    usage = [
        (web1, "app", 0.08, 200 * MiB, NOW - 7 * DAY, 150 * MiB),
        (web2, "app", 0.10, 180 * MiB, NOW - DAY, 150 * MiB),
        (web1, "proxy", 0.002, 10 * MiB, NOW - 7 * DAY, 8 * MiB),
        (web2, "proxy", 0.002, 12 * MiB, NOW - DAY, 8 * MiB),
        (db, "postgres", 0.9, 3 * GiB, NOW - 7 * DAY, 2 * GiB),
        (debug, "shell", 0.05, 50 * MiB, NOW - 2 * HOUR, 20 * MiB),
        (old, "app", 0.2, 100 * MiB, NOW - 7 * DAY, None),
    ]
    data = {
        key: [({**pod, "container": ctr}, v[i]) for pod, ctr, *v in usage if v[i] is not None]
        for i, key in enumerate(("cpu_p95", "memory_max", "first_seen", "live"))
    }

    def res(pod, container, resource, value):
        return ({**pod, "container": container, "resource": resource}, value)

    def owner(labels, kind, name):
        return ({**labels, "owner_kind": kind, "owner_name": name}, 1)

    rs = {"namespace": "shop"}
    return {
        **data,
        "requests": [
            res(web1, "app", "cpu", 0.5),
            res(web1, "app", "memory", 512 * MiB),
            res(web2, "app", "cpu", 0.5),
            res(web2, "app", "memory", 512 * MiB),
            res(db, "postgres", "cpu", 0.25),
            res(db, "postgres", "memory", 2 * GiB),
        ],
        "limits": [
            res(web1, "app", "cpu", 1.0),
            res(web1, "app", "memory", 1 * GiB),
            res(web2, "app", "cpu", 1.0),
            res(web2, "app", "memory", 1 * GiB),
        ],
        "pod_owners": [
            owner(web1, "ReplicaSet", "web-7d9c4"),
            owner(web2, "ReplicaSet", "web-7d9c4"),
            owner(db, "StatefulSet", "db"),
            owner(old, "ReplicaSet", "old-5f6b7"),
        ],
        "replicaset_owners": [
            owner({**rs, "replicaset": "web-7d9c4"}, "Deployment", "web"),
            owner({**rs, "replicaset": "old-5f6b7"}, "Deployment", "old"),
        ],
        "pod_labels": [(web1, 1), (web2, 1)],
    }


@pytest.fixture
def cluster() -> dict[str, list]:
    """Mutable canned results; tests may edit them before querying."""
    return make_cluster()


@pytest.fixture
def prometheus(cluster):
    """respx router answering /api/v1/query from `cluster`; inspect `.calls` for sent queries."""

    def answer(request: httpx.Request) -> httpx.Response:
        promql = parse_qs(request.content.decode())["query"][0]
        key = next(key for needle, key in QUERY_KEYS if needle in promql)
        return httpx.Response(200, json=vector(cluster.get(key, [])))

    with respx.mock(base_url=PROM_URL, assert_all_called=False) as router:
        router.post("/api/v1/query").mock(side_effect=answer)
        yield router


@pytest.fixture
def prom(prometheus):
    client = Prometheus(PROM_URL)
    yield client
    client.close()

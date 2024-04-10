"""Build the PromQL queries and fold per-pod results into per-workload container usage."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from .prometheus import Prometheus, PrometheusError

RATE_WINDOW = "5m"  # rate() range; works for scrape intervals up to 2.5m
STEP = "5m"  # subquery resolution

_DURATION = re.compile(r"^(\d+)([smhdw])$")
_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_NAMESPACE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
_SELECTOR_TERM = re.compile(r"^((?:[a-z0-9.-]+/)?[A-Za-z0-9_.-]+)\s*(==|!=|=)\s*([A-Za-z0-9_.-]*)$")


class MissingMetricsError(PrometheusError):
    """Prometheus answered, but the metrics this tool depends on are not there."""


@dataclass
class ContainerUsage:
    """Usage and current resources of one container across all pods of a workload."""

    namespace: str
    kind: str  # Deployment, StatefulSet, DaemonSet, ReplicaSet, Job, Pod, ...
    workload: str
    container: str
    cpu_p95: float | None = None  # cores, max over pods of the per-pod p95
    memory_max: float | None = None  # bytes, max over pods
    first_seen: float | None = None  # unix time of the oldest memory sample
    live_pods: set[str] = field(default_factory=set)  # pods reporting right now
    # Current settings (max across live pods): cores / bytes, None if unset.
    cpu_request: float | None = None
    cpu_limit: float | None = None
    memory_request: float | None = None
    memory_limit: float | None = None

    @property
    def replicas(self) -> int:
        return len(self.live_pods)


def parse_duration(value: str) -> int:
    """Seconds in a single-unit Prometheus duration such as 30m, 12h, 7d or 2w."""
    m = _DURATION.match(value)
    if not m:
        raise ValueError(f"invalid duration {value!r} (expected e.g. 12h, 7d, 2w)")
    return int(m[1]) * _SECONDS[m[2]]


def validate_namespace(name: str) -> str:
    # Validating (rather than regex-escaping) keeps the PromQL string literal trivially safe.
    if not _NAMESPACE.match(name) or len(name) > 63:
        raise ValueError(f"invalid namespace name {name!r}")
    return name


def selector_matchers(selector: str) -> list[str]:
    """Translate an equality-based label selector into kube_pod_labels matchers.

    kube-state-metrics exposes pod label `app.kubernetes.io/name` as
    `label_app_kubernetes_io_name`; set-based selectors (`in`, `notin`) are not supported.
    """
    matchers = []
    for term in filter(None, (t.strip() for t in selector.split(","))):
        m = _SELECTOR_TERM.match(term)
        if not m:
            raise ValueError(f"unsupported selector term {term!r} (use key=value or key!=value)")
        key, op, value = m.groups()
        label = "label_" + re.sub(r"[^A-Za-z0-9_]", "_", key)
        matchers.append(f'{label}{"!=" if op == "!=" else "="}"{value}"')
    return matchers


def build_queries(
    window: str, namespaces: Sequence[str] = (), selector: Sequence[str] = ()
) -> dict[str, str]:
    """All instant queries needed for one run, keyed by name."""
    scope = [f'namespace=~"{"|".join(namespaces)}"'] if namespaces else []

    def sel(*matchers: str) -> str:
        return "{" + ", ".join([*matchers, *scope]) + "}"

    by = "namespace, pod, container"
    cadvisor = sel('container!=""', 'container!="POD"')
    resources = sel('resource=~"cpu|memory"')
    controller = sel('owner_is_controller="true"')
    queries = {
        # `max by` collapses duplicate cAdvisor series (restarts, double scrapes) per container.
        "cpu_p95": (
            f"quantile_over_time(0.95, max by ({by}) "
            f"(rate(container_cpu_usage_seconds_total{cadvisor}[{RATE_WINDOW}]))[{window}:{STEP}])"
        ),
        "memory_max": (
            f"max by ({by}) (max_over_time(container_memory_working_set_bytes{cadvisor}[{window}]))"
        ),
        "first_seen": (
            f"min by ({by}) (min_over_time("
            f"timestamp(container_memory_working_set_bytes{cadvisor})[{window}:{STEP}]))"
        ),
        # Instant, like the requests/limits queries, so replicas and current settings agree.
        "live": f"max by ({by}) (container_memory_working_set_bytes{cadvisor})",
        "requests": f"max by ({by}, resource) (kube_pod_container_resource_requests{resources})",
        "limits": f"max by ({by}, resource) (kube_pod_container_resource_limits{resources})",
        "pod_owners": (
            "max by (namespace, pod, owner_kind, owner_name) "
            f"(max_over_time(kube_pod_owner{controller}[{window}]))"
        ),
        "replicaset_owners": (
            "max by (namespace, replicaset, owner_kind, owner_name) "
            f"(max_over_time(kube_replicaset_owner{sel()}[{window}]))"
        ),
    }
    if selector:
        queries["pod_labels"] = (
            f"max by (namespace, pod) (max_over_time(kube_pod_labels{sel(*selector)}[{window}]))"
        )
    return queries


def collect(
    prom: Prometheus,
    window: str,
    now: float,
    namespaces: Sequence[str] = (),
    selector: Sequence[str] = (),
) -> list[ContainerUsage]:
    """Query Prometheus and aggregate results per namespace/workload/container."""
    results = {
        name: prom.query(q, now) for name, q in build_queries(window, namespaces, selector).items()
    }

    where = f" in namespace(s) {', '.join(namespaces)}" if namespaces else ""
    if not results["cpu_p95"] and not results["memory_max"]:
        raise MissingMetricsError(
            "no container usage metrics (container_cpu_usage_seconds_total, "
            f"container_memory_working_set_bytes) found{where} over the last {window}; "
            "is the kubelet cAdvisor endpoint being scraped?"
        )
    if not results["pod_owners"]:
        raise MissingMetricsError(
            f"kube_pod_owner not found{where}; kube-state-metrics is required "
            "to map pods to their workloads"
        )
    allowed = None
    if selector:
        allowed = {(lb["namespace"], lb["pod"]) for lb, _ in results["pod_labels"]}
        if not allowed:
            raise MissingMetricsError(
                f"no pods match selector {', '.join(selector)}{where}; kube-state-metrics "
                "only exports pod labels listed in its --metric-labels-allowlist"
            )

    pod_owner = {
        (lb["namespace"], lb["pod"]): (lb["owner_kind"], lb["owner_name"])
        for lb, _ in results["pod_owners"]
    }
    rs_owner = {
        (lb["namespace"], lb["replicaset"]): (lb["owner_kind"], lb["owner_name"])
        for lb, _ in results["replicaset_owners"]
        if lb.get("owner_kind", "<none>") != "<none>"
    }
    usage: dict[tuple[str, str, str, str], ContainerUsage] = {}

    def entry(labels: dict[str, str]) -> ContainerUsage | None:
        ns, pod, container = labels.get("namespace"), labels.get("pod"), labels.get("container")
        if not (ns and pod and container) or (allowed is not None and (ns, pod) not in allowed):
            return None
        kind, name = pod_owner.get((ns, pod), ("Pod", pod))
        if kind == "ReplicaSet":  # Deployment -> ReplicaSet -> Pod
            kind, name = rs_owner.get((ns, name), (kind, name))
        key = (ns, kind, name, container)
        if key not in usage:
            usage[key] = ContainerUsage(ns, kind, name, container)
        return usage[key]

    def merge(u: ContainerUsage, attr: str, value: float, pick: Callable[..., float]) -> None:
        old = getattr(u, attr)
        setattr(u, attr, value if old is None else pick(old, value))

    for name, pick in (("cpu_p95", max), ("memory_max", max), ("first_seen", min)):
        for labels, value in results[name]:
            if u := entry(labels):
                merge(u, name, value, pick)
    for name, suffix in (("requests", "request"), ("limits", "limit")):
        for labels, value in results[name]:
            if labels.get("resource") in ("cpu", "memory") and (u := entry(labels)):
                merge(u, f"{labels['resource']}_{suffix}", value, max)
    for labels, _ in results["live"]:
        if u := entry(labels):
            u.live_pods.add(labels["pod"])

    return [usage[k] for k in sorted(usage)]

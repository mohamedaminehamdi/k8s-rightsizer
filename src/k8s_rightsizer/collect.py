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


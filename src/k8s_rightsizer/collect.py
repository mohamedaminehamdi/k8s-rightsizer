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

